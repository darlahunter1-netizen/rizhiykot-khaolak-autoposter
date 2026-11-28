"""Buffer CLI wrapper: queue inspection and post creation.

Verified against the Buffer CLI 2.3.0 schema (`buffer posts create --help`):

  * `assets` is an **ordered array**; the JSON schema says "Ordered list of
    assets on this post". A carousel is therefore several `image` entries in
    one post, not one merged image and not several posts;
  * `metadata.instagram.type` accepts `carousel`, `reel`, `post`, `story`,
    `short`, `thread`, `event`, `offer`, `whats_new`, `ghost_post`;
  * list output exposes `items[].{id,status,dueAt,channelId,text}`.

No live post is created in this module's tests; every network call is behind a
runner that tests replace.
"""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

STATUSES_OCCUPYING = {"scheduled", "buffer", "sending", "sent", "needs_approval"}
SLOT_TOLERANCE_MINUTES = 20


class BufferError(RuntimeError):
    """A safe, printable Buffer error."""


@dataclass
class Post:
    id: str
    status: str
    due_at: str
    channel_id: str
    text: str = ""


def _run(args: list[str], timeout: int = 120) -> tuple[int, str, str]:
    try:
        completed = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
    except FileNotFoundError:
        return 127, "", "the buffer CLI is not installed"
    except subprocess.TimeoutExpired:
        return 124, "", f"buffer CLI timed out after {timeout}s"
    return completed.returncode, completed.stdout or "", completed.stderr or ""


def _parse_json(text: str) -> Any:
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                return None
        return None


def parse_posts(payload: Any) -> list[Post]:
    """Normalise whatever shape the CLI returns into Post objects.

    Buffer has shipped both `items` (current) and `edges[].node` (GraphQL-era)
    shapes. Parsing both means a CLI upgrade does not silently produce an empty
    queue, which would look like "no posts" and cause duplicates.
    """
    if not isinstance(payload, dict):
        return []
    raw_items = payload.get("items")
    if raw_items is None:
        raw_items = [e.get("node") for e in payload.get("edges", []) if isinstance(e, dict)]
    posts: list[Post] = []
    for item in raw_items or []:
        if not isinstance(item, dict):
            continue
        posts.append(
            Post(
                id=str(item.get("id") or ""),
                status=str(item.get("status") or "").lower(),
                due_at=str(item.get("dueAt") or item.get("due_at") or ""),
                channel_id=str(item.get("channelId") or item.get("channel_id") or ""),
                text=str(item.get("text") or ""),
            )
        )
    return posts


def list_posts(buffer_key: str, org_id: str, channel_id: str, status: str = "") -> list[Post]:
    args = ["buffer", "posts", "list", "--organization-id", org_id,
            "--channel-id", channel_id, "--json"]
    if status:
        args += ["--status", status]
    code, out, err = _run(args)
    if code != 0:
        raise BufferError(f"buffer posts list failed ({code}): {err.strip()[:200]}")
    return parse_posts(_parse_json(out))


def slot_is_taken(posts: list[Post], due_at: str, channel_id: str,
                  tolerance_minutes: int = SLOT_TOLERANCE_MINUTES) -> bool:
    """True if something is already queued at this time on this channel.

    Parsed with datetime rather than string comparison, because the CLI has
    returned both `...Z` and `...+00:00` forms for the same instant.
    """
    from datetime import datetime, timedelta, timezone

    def parse(value: str) -> datetime | None:
        if not value:
            return None
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None

    target = parse(due_at)
    if target is None:
        raise BufferError(f"cannot read dueAt {due_at!r}")
    window = timedelta(minutes=tolerance_minutes)
    for post in posts:
        if post.channel_id and post.channel_id != channel_id:
            continue
        if post.status not in STATUSES_OCCUPYING:
            continue
        when = parse(post.due_at)
        if when is None:
            continue
        if abs(when - target) <= window:
            return True
    return False


def build_payload(
    channel_id: str,
    text: str,
    due_at: str,
    role: str,
    assets: list[dict],
) -> dict:
    """Assemble a create payload and validate it before it is sent.

    `role` is "reel" or "carousel". A carousel must carry 2-10 image assets;
    a reel exactly one video asset. Anything else is a bug worth stopping for.
    """
    if role == "reel":
        kinds = [list(a.keys())[0] for a in assets]
        if kinds != ["video"]:
            raise BufferError(f"a reel needs exactly one video asset, got {kinds}")
    elif role == "carousel":
        kinds = [list(a.keys())[0] for a in assets]
        if not 2 <= len(kinds) <= 10:
            raise BufferError(f"Instagram allows 2-10 carousel slides, got {len(kinds)}")
        if set(kinds) != {"image"}:
            raise BufferError(f"a carousel contains only image assets, got {set(kinds)}")
    else:
        raise BufferError(f"unknown role {role!r}")

    metadata = {"instagram": {"type": role, "shouldShareToFeed": True}}
    return {
        "channelId": channel_id,
        "text": text,
        "dueAt": due_at,
        "mode": "customScheduled",
        "schedulingType": "automatic",
        "assets": assets,
        "metadata": metadata,
        # Buffer flags AI-assisted posts; every visual here is generated.
        "aiAssisted": True,
    }


def validate_payload(payload: dict) -> None:
    if not payload.get("channelId"):
        raise BufferError("payload has no channelId; refusing to guess a channel")
    if not str(payload.get("dueAt", "")).endswith("Z"):
        raise BufferError("dueAt must be an ISO-8601 UTC timestamp ending in Z")
    instagram = (payload.get("metadata") or {}).get("instagram") or {}
    if instagram.get("type") not in ("reel", "carousel"):
        raise BufferError("metadata.instagram.type must be reel or carousel")
    if instagram.get("shouldShareToFeed") is not True:
        raise BufferError("metadata.instagram.shouldShareToFeed must be true")
    assets = payload.get("assets")
    if not isinstance(assets, list) or not assets:
        raise BufferError("assets must be a non-empty array")
    for asset in assets:
        if not isinstance(asset, dict) or len(asset) != 1:
            raise BufferError("each asset must be an object with exactly one media key")
        kind, body = next(iter(asset.items()))
        if kind not in ("image", "video", "document", "link"):
            raise BufferError(f"unknown asset kind {kind!r}")
        url = (body or {}).get("url")
        if not url or not str(url).startswith("https://"):
            raise BufferError("every asset needs an https URL")


def create_post(payload: dict, payload_path: Path, dry_run: bool = True) -> tuple[int, str, str]:
    """Write the payload and hand it to the CLI.

    `--dry-run` is passed by default: a live post needs an explicit decision
    from the workflow, not a default.
    """
    validate_payload(payload)
    payload_path.parent.mkdir(parents=True, exist_ok=True)
    payload_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    args = ["buffer", "posts", "create", "--input", str(payload_path)]
    if dry_run:
        args.append("--dry-run")
    return _run(args, timeout=180)


def image_asset(url: str) -> dict:
    return {"image": {"url": url}}


def video_asset(url: str, thumbnail_url: str = "") -> dict:
    body = {"url": url}
    if thumbnail_url:
        body["thumbnailUrl"] = thumbnail_url
    return {"video": body}


@dataclass
class Media:
    """A file that must be hosted before Buffer can fetch it."""

    path: Path
    kind: str           # image | video
    public_url: str = ""
    extra: dict = field(default_factory=dict)
