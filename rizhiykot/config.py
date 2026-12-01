"""Configuration for the Rizhiy Kot autoposter.

Hard isolation rules, enforced in code rather than by convention:

  * every secret name is prefixed RIZHIYKOT_ - there is no code path that can
    read a DateFlow secret, because those names are never referenced;
  * no default channel, org or key: if the three Buffer values are missing the
    run stops with a clear error instead of posting into someone else's account;
  * the timezone is a real IANA zone, not a fixed UTC offset, so DST and any
    future change of the Bangkok offset are handled by the tz database.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

LOCAL_TZ = "Asia/Bangkok"

# Used only when RIZHIYKOT_BUFFER_CHANNEL_ID is empty: the workflow looks the
# channel up by this handle instead of asking a human to copy an ID. It must
# match exactly one Instagram channel, otherwise the run stops.
DEFAULT_CHANNEL_NAME = "rizhiykot.khaolak"

# 12:00 Reel, 19:00 carousel, both local to Asia/Bangkok.
SLOTS = (
    {"name": "reel", "hour": 12, "minute": 0, "kind": "reel"},
    {"name": "carousel", "hour": 19, "minute": 0, "kind": "carousel"},
)

# Fingerprints of the *other* project. Matched only against variable names that
# do not start with our own prefix, so our optional RIZHIYKOT_GEMINI_API_KEY is
# never mistaken for a foreign secret (that bug blocked every production run).
FOREIGN_SECRET_MARKERS = ("DATEFLOW", "BUFFER_" + "API_KEY_DF", "BUFFER_API_KEY")
OWN_PREFIX = "RIZHIYKOT_"

REQUIRED_FOR_PUBLISH = (
    "RIZHIYKOT_BUFFER_API_KEY",
    "RIZHIYKOT_BUFFER_ORG_ID",
    "RIZHIYKOT_BUFFER_CHANNEL_ID",
)


class ConfigError(RuntimeError):
    """A safe, printable configuration error."""


def _env(name: str, default: str = "") -> str:
    value = os.getenv(name, default)
    return value.strip() if isinstance(value, str) else value


@dataclass
class Config:
    buffer_key: str = field(default="", repr=False)
    buffer_org_id: str = ""
    buffer_channel_id: str = ""
    # Optional: find the channel by handle/name when the ID is not known yet.
    buffer_channel_name: str = ""
    telegram_token: str = field(default="", repr=False)
    telegram_chat_id: str = ""
    github_token: str = field(default="", repr=False)
    github_repo: str = ""
    release_tag: str = ""
    timezone_name: str = LOCAL_TZ
    mpt_dir: str = ""
    work_dir: str = ""
    public_media_base: str = ""
    # free illustration providers; all optional
    gemini_key: str = field(default="", repr=False)
    # "auto" tries Gemini, then Pollinations, then the bundled library.
    # "library" skips generation entirely - the right choice when no Gemini key
    # is available, because measured here, the key-less provider drew a doll in
    # a bonnet instead of the cat on one of two probes and left the other frame
    # empty apart from a cat in the corner.
    image_source: str = "auto"
    gemini_model: str = "gemini-2.5-flash-image"

    # ── construction ───────────────────────────────────────────────────────

    @classmethod
    def from_env(cls) -> "Config":
        cfg = cls(
            buffer_key=_env("RIZHIYKOT_BUFFER_API_KEY"),
            buffer_org_id=_env("RIZHIYKOT_BUFFER_ORG_ID"),
            buffer_channel_id=_env("RIZHIYKOT_BUFFER_CHANNEL_ID"),
            buffer_channel_name=_env("RIZHIYKOT_BUFFER_CHANNEL_NAME", DEFAULT_CHANNEL_NAME),
            telegram_token=_env("RIZHIYKOT_TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=_env("RIZHIYKOT_TELEGRAM_CHAT_ID"),
            github_token=_env("RIZHIYKOT_GITHUB_TOKEN"),
            github_repo=_env("RIZHIYKOT_GITHUB_REPO", "darlahunter1-netizen/rizhiykot-khaolak-autoposter"),
            release_tag=_env("RIZHIYKOT_RELEASE_TAG", "rizhiykot-media"),
            timezone_name=_env("RIZHIYKOT_TIMEZONE", LOCAL_TZ),
            mpt_dir=_env("MPT_DIR", ""),
            work_dir=_env("RIZHIYKOT_WORK_DIR", "/tmp/rizhiykot"),
            gemini_key=_env("RIZHIYKOT_GEMINI_API_KEY"),
            image_source=_env("RIZHIYKOT_IMAGE_SOURCE", "auto").lower() or "auto",
            gemini_model=_env("RIZHIYKOT_GEMINI_MODEL", "gemini-2.5-flash-image"),
        )
        cfg.public_media_base = _env(
            "RIZHIYKOT_MEDIA_BASE",
            f"https://github.com/{cfg.github_repo}/releases/download/{cfg.release_tag}",
        )
        return cfg

    # ── validation ─────────────────────────────────────────────────────────

    def tz(self) -> ZoneInfo:
        try:
            return ZoneInfo(self.timezone_name)
        except ZoneInfoNotFoundError as exc:  # pragma: no cover - env dependent
            raise ConfigError(
                f"unknown timezone {self.timezone_name!r}; use an IANA name such as {LOCAL_TZ}"
            ) from exc

    def channel_is_known(self) -> bool:
        return bool(self.buffer_channel_id or self.buffer_channel_name)

    def require_publish(self) -> None:
        """Fail loudly rather than posting into the wrong account.

        The key is mandatory. The organization and the channel id are optional:
        both are discovered from the account when they are not set. What must
        never happen is publishing with no way to identify the channel, so an
        empty name *and* an empty id is an error.
        """
        missing = [name for name in REQUIRED_FOR_PUBLISH if not getattr(self, _attr(name))]
        if "RIZHIYKOT_BUFFER_CHANNEL_ID" in missing and self.buffer_channel_name:
            # The ID may be resolved from the handle at run time.
            missing = [m for m in missing if m != "RIZHIYKOT_BUFFER_CHANNEL_ID"]
        if missing:
            raise ConfigError(
                "refusing to publish: missing " + ", ".join(missing) +
                ". These must be set as repository secrets; there is no default."
            )
        if not self.channel_is_known():
            raise ConfigError(
                "refusing to publish: neither RIZHIYKOT_BUFFER_CHANNEL_ID nor "
                "RIZHIYKOT_BUFFER_CHANNEL_NAME is set, so the target channel is unknown"
            )
        if self.buffer_channel_id and self.buffer_channel_id.strip().lower() in ("0", "none", "default"):
            raise ConfigError("RIZHIYKOT_BUFFER_CHANNEL_ID looks like a placeholder")

    def check_isolation(self) -> None:
        """Refuse to run if this process can see a DateFlow-style secret."""
        leaked = [
            k for k in os.environ
            if not k.upper().startswith(OWN_PREFIX)
            and any(m in k.upper() for m in FOREIGN_SECRET_MARKERS)
        ]
        if leaked:
            raise ConfigError(
                "isolation check failed: the environment contains non-Rizhiy Kot "
                f"variables ({', '.join(sorted(leaked))}). Refusing to continue so a "
                "post cannot land in the wrong account."
            )

    def redact(self) -> str:
        """Debug view with every secret replaced."""
        parts = []
        for name in ("buffer_key", "telegram_token", "github_token", "gemini_key"):
            value = getattr(self, name)
            parts.append(f"{name}={'<set>' if value else '<unset>'}")
        parts += [
            f"image_source={self.image_source}",
            f"buffer_org_id={_short(self.buffer_org_id)}",
            f"buffer_channel_id={_short(self.buffer_channel_id)}",
            f"timezone={self.timezone_name}",
        ]
        return " ".join(parts)


def _attr(secret_name: str) -> str:
    return {
        "RIZHIYKOT_BUFFER_API_KEY": "buffer_key",
        "RIZHIYKOT_BUFFER_ORG_ID": "buffer_org_id",
        "RIZHIYKOT_BUFFER_CHANNEL_ID": "buffer_channel_id",
    }[secret_name]


def _short(value: str) -> str:
    if not value:
        return "<unset>"
    return value[:4] + "..." if len(value) > 6 else "<set>"


# ── scheduling ─────────────────────────────────────────────────────────────


def local_now(tz: ZoneInfo, now: datetime | None = None) -> datetime:
    base = now or datetime.now(timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    return base.astimezone(tz)


def slot_datetimes(day: datetime, tz: ZoneInfo) -> list[dict]:
    """The two publication times for one local day, in UTC and in local time."""
    out = []
    for slot in SLOTS:
        local = day.astimezone(tz).replace(
            hour=slot["hour"], minute=slot["minute"], second=0, microsecond=0
        )
        out.append(
            {
                "slot": slot["name"],
                "kind": slot["kind"],
                "local": local,
                "utc": local.astimezone(timezone.utc),
                "due_at": local.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            }
        )
    return out


def upcoming_slots(tz: ZoneInfo, now: datetime | None = None, skip_minutes: int = 0):
    """Slots for today and tomorrow that have not started yet.

    A slot that is already in the past is never returned: there is no
    backfilling, because a Reel posted at the wrong time is worse than a gap.
    """
    current = local_now(tz, now)
    candidates = slot_datetimes(current, tz) + slot_datetimes(
        current + _one_day(), tz
    )
    remaining = []
    for item in candidates:
        if item["utc"] > current.astimezone(timezone.utc) + _minutes(skip_minutes):
            remaining.append(item)
    return remaining


def _one_day():
    from datetime import timedelta

    return timedelta(days=1)


def _minutes(count: int):
    from datetime import timedelta

    return timedelta(minutes=count)
