"""Telegram notifications: silent on empty runs, loud on real failures."""
from __future__ import annotations

import json
import urllib.error
import urllib.request


class NotifyError(RuntimeError):
    """A safe, printable notification error."""


def send(token: str, chat_id: str, text: str, timeout: int = 30) -> bool:
    """Send one message. Returns False when Telegram is not configured.

    An empty run must not produce a message: the caller decides, and the
    workflow only calls this when there is something real to say.
    """
    if not token or not chat_id:
        return False
    body = json.dumps(
        {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    ).encode()
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": "rizhiykot-autoposter"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        # Never include the URL: it contains the bot token.
        raise NotifyError(f"telegram rejected the message: HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        raise NotifyError(f"telegram unreachable: {exc.reason}") from None
    return bool(payload.get("ok"))


def summary(created: int, skipped: int, failed: str = "") -> str:
    if failed:
        return f"Rizhiy Kot: FAILED\n{failed}"
    if not created and not skipped:
        return ""
    lines = [f"Rizhiy Kot: {created} post(s) scheduled"]
    if skipped:
        lines.append(f"skipped {skipped} occupied slot(s)")
    return "\n".join(lines)
