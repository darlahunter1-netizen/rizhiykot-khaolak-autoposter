"""Host media on the public GitHub Release so Buffer can fetch it.

Buffer needs a public, stable HTTPS URL. A Release asset is exactly that:
public, permanent, and served by GitHub's CDN with no expiry.

Assets are named by content hash, so re-uploading the same file is a no-op
instead of a duplicate - which also keeps retries idempotent.
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.github.com"
MAX_ASSET_BYTES = 90 * 1024 * 1024


class ReleaseError(RuntimeError):
    """A safe, printable release error."""


def _call(method: str, path: str, token: str, body: dict | None = None,
          accept: str = "application/vnd.github+json") -> tuple[int, dict]:
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": accept,
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "rizhiykot-autoposter",
    }
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(API + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            raw = response.read()
            return response.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"raw": raw[:300]}


def asset_name(path: Path) -> str:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    return f"{path.stem}-{digest}{path.suffix.lower()}"


def ensure_release(repo: str, tag: str, token: str) -> int:
    status, release = _call("GET", f"/repos/{repo}/releases/tags/{tag}", token)
    if status == 200:
        return int(release["id"])
    if status != 404:
        raise ReleaseError(f"cannot read release {tag}: HTTP {status}")
    status, created = _call("POST", f"/repos/{repo}/releases", token, {
        "tag_name": tag,
        "name": "Rizhiy Kot media",
        "body": "Public media for the Rizhiy Kot autoposter. AI illustrations, regenerated as needed.",
        "draft": False,
        "prerelease": False,
    })
    if status not in (200, 201):
        raise ReleaseError(f"cannot create release {tag}: HTTP {status} {created}")
    return int(created["id"])


def upload_asset(repo: str, release_id: int, path: Path, token: str) -> str:
    """Upload one file and return its public download URL."""
    if path.stat().st_size > MAX_ASSET_BYTES:
        raise ReleaseError(f"{path.name} is larger than the {MAX_ASSET_BYTES // 1048576} MB limit")
    name = asset_name(path)
    ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
    upload_url = (
        f"https://uploads.github.com/repos/{repo}/releases/{release_id}/assets"
        f"?name={urllib.parse.quote(name)}"
    )
    request = urllib.request.Request(
        upload_url,
        data=path.read_bytes(),
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": ctype,
            "Accept": "application/vnd.github+json",
            "User-Agent": "rizhiykot-autoposter",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=600) as response:
            payload = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        if exc.code == 422 and "already_exists" in body:
            # Idempotent retry: the same bytes are already hosted.
            return existing_asset_url(repo, release_id, name, token)
        raise ReleaseError(f"upload of {path.name} failed: HTTP {exc.code} {body[:200]}") from None
    return str(payload.get("browser_download_url") or "")


def existing_asset_url(repo: str, release_id: int, name: str, token: str) -> str:
    status, assets = _call("GET", f"/repos/{repo}/releases/{release_id}/assets?per_page=100", token)
    if status != 200:
        raise ReleaseError(f"cannot list release assets: HTTP {status}")
    for asset in assets if isinstance(assets, list) else assets.get("assets", []):
        if asset.get("name") == name:
            return str(asset.get("browser_download_url") or "")
    raise ReleaseError(f"{name} was reported as existing but is not in the release")


def upload_many(cfg, paths: list[Path]) -> list[str]:
    """Upload in order; the order is the carousel order, so it must be preserved."""
    if not cfg.github_token:
        raise ReleaseError("RIZHIYKOT_GITHUB_TOKEN is required to host media")
    if not cfg.github_repo:
        raise ReleaseError("RIZHIYKOT_GITHUB_REPO is not set")
    release_id = ensure_release(cfg.github_repo, cfg.release_tag, cfg.github_token)
    urls = []
    for path in paths:
        url = upload_asset(cfg.github_repo, release_id, path, cfg.github_token)
        if not url.startswith("https://"):
            raise ReleaseError(f"no public URL for {path.name}")
        urls.append(url)
    return urls
