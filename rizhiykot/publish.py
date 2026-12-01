"""Orchestration: one slot in, one scheduled post out.

The order is deliberate and idempotent:

  1. refuse to run at all if the environment looks like DateFlow's;
  2. read the Buffer queue and skip a slot that is already occupied;
  3. build the media, upload it to the public release;
  4. validate the payload, dry-run it, then re-check the slot and create it;
  5. never backfill: a slot in the past is skipped, not published late.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import buffer as buffer_mod
from . import frames as frames_mod, generate as generate_mod, render as render_mod, scenes as scenes_mod
from .config import Config, ConfigError
from .state import State


class PublishError(RuntimeError):
    """A safe, printable publish error."""


@dataclass
class SlotPlan:
    slot: str
    kind: str
    due_at: str
    local_label: str
    scene_id: str = ""
    skip_reason: str = ""
    media: list[Path] = field(default_factory=list)
    public_urls: list[str] = field(default_factory=list)
    created: bool = False
    dry_run: bool = False

    @property
    def skipped(self) -> bool:
        return bool(self.skip_reason)


def _log(message: str) -> None:
    print(message, flush=True)


def reload_scenes() -> list[scenes_mod.Scene]:
    return scenes_mod.load_scenes()


def plan_slot(cfg: Config, state: State, kind: str, day_key: str) -> scenes_mod.Scene:
    """Pick the scene deterministically and remember it in the state file."""
    bank = reload_scenes()
    ok, reason = True, "ok"
    valid = []
    for scene in bank:
        passed, why = scenes_mod.validate_scene(scene)
        if passed:
            valid.append(scene)
        else:
            _log(f"  skip scene {scene.id}: {why}")
    if not valid:
        raise PublishError("the scene bank has no valid scenes left")

    known = state.scene_for(day_key, kind)
    if known:
        match = next((s for s in valid if s.id == known), None)
        if match:
            return match

    used = state.used_ids()
    chosen = scenes_mod.choose_for_slot(valid, kind, used, day_index=state.day_index(day_key))
    state.remember_scene(day_key, kind, chosen.id)
    return chosen


def _copy_as_png(source: Path, target: Path) -> Path:
    """MPT accepts images by path; normalise to PNG so a JPEG never surprises it."""
    from PIL import Image as PILImage

    with PILImage.open(source) as image:
        image.convert("RGB").save(target, "PNG")
    return target


def build_media(cfg: Config, scene: scenes_mod.Scene, work: Path) -> tuple[list[Path], str]:
    """Return the files to host and a one-word description of where they came from.

    Every picture is **generated at run time** from the text of its own slide
    (`rizhiykot/generate.py`). The only key-less image service rate-limits hard
    - measured here, roughly one request in three succeeds and the rest answer
    402, which is a quota, not a bill - so generation retries with backoff,
    crops the provider's caption off, and falls back to the bundled library
    picture for any single slot it could not fill. A post always publishes;
    it never waits forever for an image.
    """
    work.mkdir(parents=True, exist_ok=True)
    source = "generated"

    if scene.kind == "carousel":
        from .carousel import build_carousel

        # One generated picture per slide, drawn from that slide's own text, so
        # no two slides in a carousel show the same scene.
        texts = [scene.hook_ru, *scene.slides_ru, scene.cta_ru]
        made = generate_mod.build_set(
            texts, work / f"{scene.id}_pics", prefix=f"{scene.id}_",
            gemini_key=cfg.gemini_key, gemini_model=cfg.gemini_model,
            mode=cfg.image_source,
        )
        _log(f"  pictures: {[m.source for m in made]}")
        if any(m.source == "library" for m in made):
            source = "generated+library"
        chosen = [m.path for m in made]
        slides = build_carousel(
            background=chosen[0],
            title=scene.hook_ru,
            kicker="Rizhiy Kot",
            slides_text=scene.slides_ru,
            cta=scene.cta_ru,
            handle="@rizhiykot.khaolak",
            out_dir=work / f"{scene.id}_slides",
            backgrounds=chosen,
        )
        _log(f"  slides: {len(slides)}")
        return [s.path for s in slides], source

    # A real cut, not crops of one drawing: each phrase of the script gets the
    # picture whose scene it describes. The words are split into as many
    # segments as the video needs, and the library answers each segment.
    shot_dir = work / f"{scene.id}_shots"
    shot_dir.mkdir(parents=True, exist_ok=True)
    segments = frames_mod.split_script(scene.voiceover(), 5)
    made = generate_mod.build_set(
        segments, shot_dir, prefix="shot_",
        gemini_key=cfg.gemini_key, gemini_model=cfg.gemini_model,
        mode=cfg.image_source,
    )
    if any(m.source == "library" for m in made):
        source = "generated+library"
    materials = [m.path for m in made]
    _log(f"  pictures: {[m.source for m in made]}")
    card = frames_mod.build_end_card(shot_dir, scene.cta_ru, "@rizhiykot.khaolak")
    materials.append(card.path)
    _log(f"  shots: {[p.name for p in materials]}")
    _log(f"  picture source: {source}")

    if os.getenv("RIZHIYKOT_NO_RENDER") == "1":
        _log("  render: skipped (RIZHIYKOT_NO_RENDER=1)")
        return [], source

    reel = _render_native(scene, materials, work)
    if reel is None:
        _log("  native render unavailable, falling back to MoneyPrinterTurbo")
        reel = _render_mpt(cfg, scene, materials, work)
    if reel is None:
        _log("  render: skipped (dry run)")
        return [], source
    _log(f"  reel: {reel.path.name} {reel.duration:.1f}s {reel.width}x{reel.height}")
    return [reel.path], source


def _render_native(scene: scenes_mod.Scene, materials: list[Path], work: Path):
    """Voice -> timed subtitles -> ffmpeg. The default path.

    Returns None when the tooling is missing (no Piper, no ffmpeg) so the
    caller can fall back; a *failed* render raises, because a silent fallback
    would hide a real defect behind a slower renderer that happens to work.
    """
    try:
        from . import assemble as assemble_mod
        from . import voice as voice_mod
    except ImportError as exc:  # pragma: no cover - installed together
        _log(f"  native render: not importable ({exc})")
        return None
    if not voice_mod.available():
        return None

    voiceover = voice_mod.build_voiceover(scene.voiceover(), work)
    _log(f"  voice: {voiceover.voice} {voiceover.duration:.1f}s, "
         f"{len(voiceover.sentences)} sentence(s) timed")
    durations = assemble_mod.plan_durations(voiceover.duration, len(materials))
    cues = assemble_mod.cues_from_sentences(voiceover.sentences)
    font = Path(__file__).resolve().parent.parent / "brand" / assemble_mod.FONT
    result = assemble_mod.assemble(
        shots=materials,
        labels=[Path(m).stem for m in materials],
        durations=durations,
        voiceover=voiceover.path,
        sentences=cues,
        font_path=font,
        work=work / "assembly",
        out_path=work / f"reel_{scene.id}.mp4",
    )
    _log(f"  subtitles: {len(result.subtitles)} cue(s), all verbatim")
    return result


def _render_mpt(cfg: Config, scene: scenes_mod.Scene, materials: list[Path], work: Path):
    """The old renderer, kept as a fallback for machines without Piper."""
    if not cfg.mpt_dir or not (Path(cfg.mpt_dir) / "cli.py").exists():
        return None
    estimate = max(6.0, len(scene.voiceover()) / 14.0)
    return render_mod.render_reel(
        script=scene.voiceover(),
        illustration=materials[0],
        terms=scene.terms,
        mpt_dir=Path(cfg.mpt_dir),
        out_dir=work,
        dry_run=False,
        illustrations=materials,
        clip_seconds=frames_mod.clip_seconds(estimate, len(materials)),
        trim_to=estimate + 0.4,
    )


def schedule_day(
    cfg: Config,
    state: State,
    slots: list[dict],
    *,
    live: bool = False,
    work: Path | None = None,
) -> list[SlotPlan]:
    """Prepare and (optionally) create posts for the given future slots."""
    cfg.check_isolation()
    if live:
        cfg.require_publish()
        org_id, channel_id = ensure_target(cfg)
        if not channel_id:
            raise ConfigError("no Buffer channel was resolved; refusing to publish")
    elif cfg.buffer_key:
        # A dry run with a real key checks the channel and the queue too, so the
        # first live run is never the first time a problem shows up. It still
        # cannot create anything: creating is gated on `live`.
        org_id, channel_id = ensure_target(cfg)
        if not channel_id:
            raise ConfigError("no Buffer channel was resolved; refusing to plan")
    else:
        org_id, channel_id = cfg.buffer_org_id, cfg.buffer_channel_id

    work = work or Path(cfg.work_dir)
    plans: list[SlotPlan] = []

    existing = []
    if cfg.buffer_key and org_id and channel_id:
        try:
            existing = buffer_mod.list_posts(cfg.buffer_key, org_id, channel_id)
            _log(f"  buffer queue: {len(existing)} post(s) visible")
        except buffer_mod.BufferError as exc:
            if live:
                raise PublishError(str(exc)) from exc
            _log(f"  buffer queue unavailable ({exc}); continuing in dry run")
    else:
        _log("  buffer is not configured: queue and slots are not checked")

    for slot in slots:
        plan = SlotPlan(
            slot=slot["slot"],
            kind=slot["kind"],
            due_at=slot["due_at"],
            local_label=slot["local"].strftime("%Y-%m-%d %H:%M %Z"),
        )
        plans.append(plan)

        if existing and buffer_mod.slot_is_taken(existing, plan.due_at, channel_id):
            plan.skip_reason = "slot already occupied in Buffer"
            _log(f"  {plan.slot}: skip, already scheduled at {plan.local_label}")
            continue

        day_key = slot["local"].strftime("%Y-%m-%d")
        scene = plan_slot(cfg, state, plan.kind, day_key)
        plan.scene_id = scene.id
        _log(f"  {plan.slot}: {scene.id} '{scene.hook_ru}' for {plan.local_label}")

        plan.dry_run = not live
        if not live:
            _log("    dry run: media is not generated and nothing is sent")
            continue

        try:
            media, source = build_media(cfg, scene, work / scene.id)
        except render_mod.RenderError as exc:
            # A render failure must fail the run loudly: the slot stays empty
            # (never backfilled) and somebody is told, instead of a broken Reel
            # sitting in the queue.
            raise PublishError(f"{scene.id}: {exc}") from exc
        if not media:
            raise PublishError(f"{scene.id}: no media was produced")
        plan.media = media

        uploader = _uploader(cfg)
        urls = uploader(media)
        plan.public_urls = urls
        _log(f"    hosted {len(urls)} file(s) from {source}")

        role = "reel" if scene.kind == "reel" else "carousel"
        if role == "reel":
            assets = [buffer_mod.video_asset(urls[0])]
        else:
            assets = [buffer_mod.image_asset(url) for url in urls]

        payload = buffer_mod.build_payload(
            channel_id, scene.caption(), plan.due_at, role, assets
        )
        buffer_mod.validate_payload(payload)

        payload_path = work / f"{scene.id}_payload.json"
        code, out, err = buffer_mod.create_post(
            payload, payload_path, dry_run=True, env={"BUFFER_API_KEY": cfg.buffer_key}
        )
        if code != 0:
            raise PublishError(f"buffer dry-run rejected the payload: {err.strip()[:300]}")

        # Re-check right before the real call: another run may have filled it.
        fresh = buffer_mod.list_posts(cfg.buffer_key, cfg.buffer_org_id, channel_id)
        if buffer_mod.slot_is_taken(fresh, plan.due_at, channel_id):
            plan.skip_reason = "slot was taken by a concurrent run"
            _log("    skip: the slot was taken while we prepared it")
            continue

        code, out, err = buffer_mod.create_post(
            payload, payload_path, dry_run=False, env={"BUFFER_API_KEY": cfg.buffer_key}
        )
        if code != 0:
            raise PublishError(f"buffer refused the post: {err.strip()[:300]}")
        plan.created = True
        _log("    post created")

    state.save()
    return plans


def ensure_target(cfg: Config) -> tuple[str, str]:
    """Return (organization id, channel id), discovering whatever is missing.

    A wrong or ambiguous match stops the run; there is no default channel.
    """
    if not cfg.buffer_key:
        return cfg.buffer_org_id, cfg.buffer_channel_id

    org_id = buffer_mod.resolve_organization(cfg.buffer_key, cfg.buffer_org_id)
    _log(f"  organization: …{org_id[-4:]}")

    if cfg.buffer_channel_id:
        _log(f"  channel: using the configured id (…{cfg.buffer_channel_id[-4:]})")
        return org_id, cfg.buffer_channel_id

    channel = buffer_mod.resolve_channel(cfg.buffer_key, org_id, cfg.buffer_channel_name)
    _log(
        f"  channel: {channel.service} '{channel.name or channel.display_name}' "
        f"resolved from {cfg.buffer_channel_name!r} (id …{channel.id[-4:]})"
    )
    return org_id, channel.id


def _uploader(cfg: Config):
    from .release import upload_many

    return lambda paths: upload_many(cfg, paths)
