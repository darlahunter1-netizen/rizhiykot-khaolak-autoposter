"""Build a preview of a Reel and a carousel without touching Buffer.

    python -m tools.preview --scene RK-R01 --scene RK-C01 --out preview

What it does:

  * makes the illustrations (Pollinations, then the mascot as a fallback);
  * builds the carousel slides with Pillow, exactly as production does;
  * renders the Reel through MoneyPrinterTurbo, exactly as production does;
  * prints the payload that *would* be sent to Buffer, and stops.

What it cannot do: create a post. There is no code path from here to Buffer.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rizhiykot import buffer as buffer_mod          # noqa: E402
from rizhiykot import illustrations, render, scenes  # noqa: E402


def log(message: str) -> None:
    print(message, flush=True)


def illustration_for(scene, work: Path) -> Path:
    """Pollinations first; the bundled mascot if the free tier is unavailable."""
    image = illustrations.make_image(
        scene.illustration,
        work / f"{scene.id}.png",
        pollinations_enabled=True,
        gemini_key="",
        gemini_model="",
    )
    log(f"  illustration: {image.path.name} ({image.source}, {image.width}x{image.height})")
    return image.path


def build_carousel(scene, background: Path, work: Path) -> list[Path]:
    from rizhiykot.carousel import build_carousel as build

    slides = build(
        background=background,
        title=scene.hook_ru,
        kicker="Rizhiy Kot",
        slides_text=scene.slides_ru,
        cta=scene.cta_ru,
        handle="@rizhiykot.khaolak",
        out_dir=work / f"{scene.id}_slides",
    )
    log(f"  slides: {len(slides)}")
    return [s.path for s in slides]


def build_reel(scene, background: Path, work: Path, mpt_dir: Path) -> Path | None:
    if not (Path(mpt_dir) / "cli.py").exists():
        log(f"  render: skipped, MoneyPrinterTurbo is not at {mpt_dir}")
        return None
    rendered = render.render_reel(
        script=scene.voiceover(),
        illustration=background,
        terms=scene.terms,
        mpt_dir=Path(mpt_dir),
        out_dir=work,
        dry_run=False,
    )
    if rendered is None:
        log("  render: skipped")
        return None
    log(f"  reel: {rendered.path.name} {rendered.duration:.1f}s "
        f"{rendered.width}x{rendered.height} {rendered.size_bytes // 1024} KB")
    return rendered.path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render a preview, publish nothing")
    parser.add_argument("--scene", action="append", required=True,
                        help="scene id, e.g. RK-R01 or RK-C01 (repeatable)")
    parser.add_argument("--out", default="preview")
    parser.add_argument("--mpt-dir", default="none",
                        help="'none' uses the native assembler; a path enables the MPT fallback")
    parser.add_argument("--allow-download", action="store_true",
                        help="allow the free image provider (it is rate limited)")
    args = parser.parse_args(argv)

    work = Path(args.out).resolve()
    work.mkdir(parents=True, exist_ok=True)
    bank = {s.id: s for s in scenes.load_scenes()}

    produced: list[dict] = []
    for scene_id in args.scene:
        scene = bank.get(scene_id)
        if scene is None:
            print(f"unknown scene {scene_id}", file=sys.stderr)
            return 2
        log(f"\n{scene.id} ({scene.kind}): {scene.hook_ru}")

        ok, why = scenes.validate_scene(scene)
        if not ok:
            print(f"refusing to render: {why}", file=sys.stderr)
            return 1

        # Same orchestration as production: generated pictures per slide, the
        # native assembler for the Reel. A preview that takes a different code
        # path is a preview of the wrong thing.
        from rizhiykot import config, publish

        cfg = config.Config.from_env()
        cfg.mpt_dir = "" if args.mpt_dir in ("", "none") else args.mpt_dir
        media, source = publish.build_media(cfg, scene, work / scene.id)
        files = media
        role = "reel" if scene.kind == "reel" else "carousel"
        log(f"  media: {[p.name for p in files]} (pictures: {source})")

        assets = ([buffer_mod.image_asset("https://example.invalid/x.png")] * len(files)
                  if role == "carousel" else [buffer_mod.video_asset("https://example.invalid/x.mp4")])
        payload = buffer_mod.build_payload(
            "PREVIEW-CHANNEL", scene.caption(), "2026-12-01T05:00:00Z", role, assets
        )
        buffer_mod.validate_payload(payload)
        produced.append({
            "scene": scene.id,
            "kind": scene.kind,
            "files": [str(p) for p in files],
            "payload_ok": True,
            "caption_preview": scene.caption()[:200],
        })
        log(f"  payload: valid ({role}, {len(assets)} asset(s)) — not sent")

    (work / "preview.json").write_text(
        json.dumps(produced, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    log(f"\ndone: {work}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
