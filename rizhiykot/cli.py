"""Entry point used by the workflow.

    python -m rizhiykot.cli plan      # what would happen today, no side effects
    python -m rizhiykot.cli publish   # real run; needs --live to touch Buffer
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import Config, ConfigError, local_now, upcoming_slots
from .notify import NotifyError, send, summary
from .publish import PublishError, schedule_day
from .scenes import SceneError, load_scenes, validate_all
from .state import State

STATE_PATH = Path(".rizhiykot-state.json")


def cmd_channels(cfg: Config) -> int:
    """Read-only look at the Buffer account: organization and channels.

    This exists so the first real run can be prepared without a human copying
    IDs and without any risk: it lists what the key can see and stops.
    """
    from . import buffer as buffer_mod

    if not cfg.buffer_key:
        print("RIZHIYKOT_BUFFER_API_KEY is not set; nothing to look at", file=sys.stderr)
        return 1
    org = cfg.buffer_org_id
    try:
        if not org:
            org = buffer_mod.first_organization(cfg.buffer_key)
            if not org:
                print("the key belongs to no organization", file=sys.stderr)
                return 1
            print(f"organization: discovered (…{org[-4:]})")
        else:
            print(f"organization: from the secret (…{org[-4:]})")
        channels = buffer_mod.list_channels(cfg.buffer_key, org)
    except buffer_mod.BufferError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if not channels:
        print("no channels are connected to this organization")
        return 1
    for channel in channels:
        marker = ""
        if channel.service == "instagram" and cfg.buffer_channel_name:
            wanted = cfg.buffer_channel_name.lower().lstrip("@")
            if wanted in channel.handles:
                marker = "  <- this one"
        print(f"  {channel.service:12s} {channel.name or channel.display_name or channel.id}{marker}")

    instagram = [c for c in channels if c.service == "instagram"]
    print(f"instagram channels: {len(instagram)}")
    if cfg.buffer_channel_id:
        print(f"channel: pinned by RIZHIYKOT_BUFFER_CHANNEL_ID (…{cfg.buffer_channel_id[-4:]})")
        return 0
    try:
        picked = buffer_mod.resolve_channel(cfg.buffer_key, org, cfg.buffer_channel_name)
    except buffer_mod.BufferError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"channel: would use {picked.service} '{picked.name or picked.display_name}' "
          f"(id …{picked.id[-4:]})")
    return 0


def cmd_validate() -> int:
    scenes = load_scenes()
    failures = 0
    for scene_id, ok, why in validate_all(scenes):
        print(("  ok   " if ok else "  FAIL ") + scene_id + ("" if ok else f"  {why}"))
        failures += 0 if ok else 1
    print(f"scenes: {len(scenes)}, invalid: {failures}")
    return 1 if failures else 0


def cmd_plan(cfg: Config) -> int:
    tz = cfg.tz()
    now = local_now(tz)
    slots = upcoming_slots(tz, now)
    print(f"now: {now.strftime('%Y-%m-%d %H:%M %Z')} ({cfg.timezone_name})")
    if not slots:
        print("no future slots in the next two days; nothing to do")
        return 0
    bank = load_scenes()
    for slot in slots:
        print(f"  {slot['slot']:9s} {slot['local'].strftime('%Y-%m-%d %H:%M %Z')} -> {slot['due_at']}")
    pool = {"reel": [s for s in bank if s.kind == "reel"],
            "carousel": [s for s in bank if s.kind == "carousel"]}
    for kind, items in pool.items():
        print(f"  {kind}: {len(items)} scenes available")
    return 0


def cmd_plan_only(cfg: Config) -> int:
    """Planning never needs credentials; a missing key must not hide the plan."""
    return cmd_publish(cfg, live=False)


def cmd_publish(cfg: Config, live: bool) -> int:
    tz = cfg.tz()
    now = local_now(tz)
    slots = upcoming_slots(tz, now)
    print(f"mode: {'LIVE' if live else 'dry run'}  now: {now.strftime('%Y-%m-%d %H:%M %Z')}")
    if not slots:
        # An empty run is a success and must stay silent.
        print("no upcoming slots; exiting 0 without notification")
        return 0

    state = State(STATE_PATH)
    try:
        plans = schedule_day(cfg, state, slots, live=live)
    except (ConfigError, PublishError, SceneError) as exc:
        message = summary(0, 0, str(exc))
        print(f"error: {exc}", file=sys.stderr)
        try:
            send(cfg.telegram_token, cfg.telegram_chat_id, message)
        except NotifyError as notify_exc:
            print(f"notification also failed: {notify_exc}", file=sys.stderr)
        return 1

    created = sum(1 for p in plans if p.created)
    skipped = sum(1 for p in plans if p.skipped)
    # Dry runs and "every slot was already taken" are both normal evenings:
    # they must not wake anyone up.
    print(json.dumps(
        [{"slot": p.slot, "scene": p.scene_id, "created": p.created,
          "skipped": p.skip_reason, "urls": len(p.public_urls)} for p in plans],
        ensure_ascii=False, indent=2,
    ))
    if not live:
        print("dry run: not notifying, nothing was published")
        return 0
    if created == 0:
        print("nothing was created; not notifying")
        return 0
    text = summary(created, skipped)
    if text:
        try:
            send(cfg.telegram_token, cfg.telegram_chat_id, text)
        except NotifyError as exc:
            print(f"notification failed: {exc}", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rizhiy Kot autoposter")
    parser.add_argument("command",
                        choices=["validate", "plan", "publish", "plan-only", "channels"])
    parser.add_argument("--live", action="store_true",
                        help="create real Buffer posts; without it everything is a dry run")
    args = parser.parse_args(argv)

    if args.command == "validate":
        return cmd_validate()

    try:
        cfg = Config.from_env()
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 1

    if args.command == "plan-only":
        print("config: not required for a dry run")
        return cmd_plan_only(cfg)
    if args.command == "channels":
        return cmd_channels(cfg)
    print(f"config: {cfg.redact()}")
    if args.command == "plan":
        return cmd_plan(cfg)
    return cmd_publish(cfg, live=args.live)


if __name__ == "__main__":
    raise SystemExit(main())
