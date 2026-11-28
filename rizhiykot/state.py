"""Small JSON state file: which scene went to which day, and what was used.

Kept deliberately dumb and greppable. A retried workflow reads the same file,
so a rerun cannot silently pick a different scene for a slot that may already
be queued.
"""
from __future__ import annotations

import json
from pathlib import Path

DEFAULT_PATH = Path(".rizhiykot-state.json")


class State:
    def __init__(self, path: Path | None = None):
        self.path = Path(path or DEFAULT_PATH)
        self.data: dict = {"days": {}, "used": []}
        if self.path.exists():
            try:
                self.data = json.loads(self.path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                self.data = {"days": {}, "used": []}
        self.data.setdefault("days", {})
        self.data.setdefault("used", [])

    # ── reads ──────────────────────────────────────────────────────────────

    def scene_for(self, day_key: str, kind: str) -> str:
        return (self.data["days"].get(day_key) or {}).get(kind, "")

    def used_ids(self) -> set[str]:
        return set(self.data["used"])

    def day_index(self, day_key: str) -> int:
        """Stable per-day index, so the choice does not depend on wall-clock time."""
        try:
            from datetime import date

            return date.fromisoformat(day_key).toordinal()
        except ValueError:
            return 0

    # ── writes ─────────────────────────────────────────────────────────────

    def remember_scene(self, day_key: str, kind: str, scene_id: str) -> None:
        self.data["days"].setdefault(day_key, {})[kind] = scene_id
        if scene_id not in self.data["used"]:
            self.data["used"].append(scene_id)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
