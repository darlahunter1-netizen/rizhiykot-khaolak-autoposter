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
import os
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


def _run(args: list[str], timeout: int = 120,
         env: dict[str, str] | None = None) -> tuple[int, str, str]:
    """Run the Buffer CLI. The key goes through the environment, never argv.

    DateFlow passes it the same way, and argv is visible in `ps` to every other
    process on the runner.
    """
    merged = dict(os.environ)
    merged.setdefault("NO_COLOR", "1")
    for name, value in (env or {}).items():
        if value:
            merged[name] = value
    try:
        completed = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False, env=merged,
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


# Verified against Buffer CLI 2.3.0 (`buffer posts list --help`): the command
# has **no** `--channel-id` and no `--status` flag. Filters travel inside the
# `--json` input as `filter.channelIds` / `filter.status`, and `--fields` keeps
# the response small. Passing the old flags made every live run die on the
# queue check, so this shape is asserted by tests.
LIST_FIELDS = "items.{id,status,dueAt,channelId,text},pageInfo.{hasNextPage,endCursor}"


def posts_list_args(org_id: str, channel_id: str, limit: int = 100,
                    fields: str = LIST_FIELDS) -> list[str]:
    payload = {"organizationId": org_id, "filter": {"channelIds": [channel_id]}}
    return ["buffer", "posts", "list", "--json", json.dumps(payload, ensure_ascii=False),
            "--fields", fields, "--limit", str(limit), "--output", "json"]


def list_posts(buffer_key: str, org_id: str, channel_id: str, status: str = "") -> list[Post]:
    """Future posts on exactly this channel.

    The status filter is left out on purpose: Buffer's status enum has changed
    over time and a legacy value must still be visible, otherwise an occupied
    slot would look empty and the post would be duplicated.
    """
    args = posts_list_args(org_id, channel_id)
    code, out, err = _run(args, env={"BUFFER_API_KEY": buffer_key})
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

    # Buffer's Instagram vocabulary has no "carousel": the API rejects it with
    # "Instagram does not support the 'carousel' post type. Valid types are
    # post, story, or reel." A carousel is a plain `post` carrying an ordered
    # list of images, which is exactly what the `assets` array already is.
    # Found on the first live run; no amount of offline testing shows it.
    post_type = "reel" if role == "reel" else "post"
    metadata = {"instagram": {"type": post_type, "shouldShareToFeed": True}}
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
    if instagram.get("type") not in ("reel", "post"):
        raise BufferError(
            "metadata.instagram.type must be 'reel' or 'post' "
            "(Buffer rejects 'carousel'; a carousel is a post with several images)")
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


def create_post(payload: dict, payload_path: Path, dry_run: bool = True,
               env: dict[str, str] | None = None) -> tuple[int, str, str]:
    """Write the payload and hand it to the CLI.

    `--dry-run` is passed by default: a live post needs an explicit decision
    from the workflow, not a default.
    """
    validate_payload(payload)
    payload_path.parent.mkdir(parents=True, exist_ok=True)
    payload_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if dry_run:
        # `--dry-run` is dropped when `--input`/`--json` is used: the CLI builds
        # its argument base from the JSON source and only merges pagination on
        # top, so a `--dry-run` flag alongside `--input` is silently ignored and
        # the post would be created for real. A dry run therefore passes the
        # whole payload inline, where `--dry-run` is honoured.
        args = ["buffer", "posts", "create", "--json",
                json.dumps(payload, ensure_ascii=False), "--dry-run", "--output", "json"]
    else:
        args = ["buffer", "posts", "create", "--input", str(payload_path)]
    return _run(args, timeout=180, env=env)


# ── channel resolution ───────────────────────────────────────────────────────

# `channels list` returns a plain list (dataPath "channels"), not a connection,
# so the fields are top-level dotted paths - NOT `items.{...}`. Verified against
# the CLI: the items form exits 2 with "Unknown field path(s)".
CHANNELS_FIELDS = "id,name,service,displayName,descriptor,externalLink"


@dataclass
class Channel:
    id: str
    name: str = ""
    display_name: str = ""
    service: str = ""
    descriptor: str = ""
    external_link: str = ""

    @property
    def handles(self) -> list[str]:
        """Every string a user could reasonably type for this channel."""
        values = []
        for raw in (self.name, self.display_name, self.descriptor, self.external_link):
            if not raw:
                continue
            text = str(raw).strip()
            values.append(text.lower())
            if "instagram.com/" in text:
                tail = text.rstrip("/").rsplit("/", 1)[-1]
                values.append(tail.lower())
            if text.startswith("@"):
                values.append(text[1:].lower())
        return [v for v in dict.fromkeys(values) if v]


def parse_channels(payload: Any) -> list[Channel]:
    """Accept every shape the CLI has used for a channel list."""
    raw_items: Any = payload
    if isinstance(payload, dict):
        for key in ("channels", "items", "data"):
            if isinstance(payload.get(key), list):
                raw_items = payload[key]
                break
        else:
            raw_items = [e.get("node") for e in payload.get("edges", []) if isinstance(e, dict)]
    channels: list[Channel] = []
    for item in raw_items or []:
        if not isinstance(item, dict):
            continue
        channels.append(
            Channel(
                id=str(item.get("id") or ""),
                name=str(item.get("name") or ""),
                display_name=str(item.get("displayName") or item.get("display_name") or ""),
                service=str(item.get("service") or ""),
                descriptor=str(item.get("descriptor") or ""),
                external_link=str(item.get("externalLink") or item.get("external_link") or ""),
            )
        )
    return channels


ACCOUNT_FIELDS = "id,name,organizations.{id,name}"


def parse_organizations(payload: Any) -> list[str]:
    """Organization ids from an `account` response: one or many accounts."""
    found: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            orgs = node.get("organizations")
            if isinstance(orgs, list):
                for org in orgs:
                    if isinstance(org, dict) and org.get("id"):
                        found.append(str(org["id"]))
            for value in node.values():
                if isinstance(value, (dict, list)) and value is not node.get("organizations"):
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(payload)
    return list(dict.fromkeys(found))


def first_organization(buffer_key: str) -> str:
    """The only organization on this key, or "" when there is not exactly one."""
    args = ["buffer", "account", "--fields", ACCOUNT_FIELDS, "--output", "json"]
    code, out, err = _run(args, env={"BUFFER_API_KEY": buffer_key})
    if code != 0:
        raise BufferError(f"buffer account failed ({code}): {err.strip()[:200]}")
    orgs = parse_organizations(_parse_json(out))
    if len(orgs) == 1:
        return orgs[0]
    if not orgs:
        raise BufferError("no organization is visible to this key")
    raise BufferError(
        f"this key sees {len(orgs)} organizations; set RIZHIYKOT_BUFFER_ORG_ID "
        "explicitly so the run cannot land in the wrong workspace"
    )


def resolve_organization(buffer_key: str, configured: str) -> str:
    return configured or first_organization(buffer_key)


def list_channels(buffer_key: str, org_id: str) -> list[Channel]:
    args = ["buffer", "channels", "list", "--organization-id", org_id,
            "--fields", CHANNELS_FIELDS, "--output", "json"]
    code, out, err = _run(args, env={"BUFFER_API_KEY": buffer_key})
    if code != 0:
        raise BufferError(f"buffer channels list failed ({code}): {err.strip()[:200]}")
    return parse_channels(_parse_json(out))


def resolve_channel(buffer_key: str, org_id: str, wanted: str) -> Channel:
    """Find exactly one channel by handle.

    Ambiguity is an error, never a guess: two Instagram profiles matching the
    same handle means the account changed, and posting to the wrong one is
    unrecoverable. The error lists what was found, so the fix is obvious.
    """
    wanted_norm = wanted.strip().lower().lstrip("@")
    if not wanted_norm:
        raise BufferError("no channel id and no channel name to search for")
    channels = list_channels(buffer_key, org_id)
    matches = []
    for channel in channels:
        handles = channel.handles
        exact = wanted_norm in handles
        # A display name like "Rizhiy Kot Khaolak" may not contain the handle,
        # but an account URL usually does, so fall back to a substring check.
        loose = any(wanted_norm in h for h in handles)
        if exact or loose:
            matches.append(channel)
    exact_matches = [c for c in matches if wanted_norm in c.handles]
    pool = exact_matches or matches
    if not pool:
        listing = ", ".join(f"{c.service}:{c.name or c.id}" for c in channels) or "none"
        raise BufferError(
            f"no channel matches {wanted!r} in this organization. Channels seen: {listing}. "
            "Refusing to post: there is no fallback channel."
        )
    if len(pool) > 1:
        listing = ", ".join(f"{c.service}:{c.name or c.id}" for c in pool)
        raise BufferError(
            f"{wanted!r} matches {len(pool)} channels ({listing}); refusing to guess. "
            "Set RIZHIYKOT_BUFFER_CHANNEL_ID explicitly."
        )
    return pool[0]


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
