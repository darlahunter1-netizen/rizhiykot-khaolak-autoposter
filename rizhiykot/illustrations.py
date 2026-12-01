"""Image creation for Rizhiy Kot.

Order of attempts, cheapest and most dependable first:

  1. Pollinations (free, no key, no signup). Their terms allow reuse of the
     output; we send a fixed seed so a retried run produces the same picture.
  2. Gemini image model, only if the user has added a free-tier key.
  3. The mascot SVG in brand/mascot.svg, rendered locally with ffmpeg.

Step 3 always works: it needs no network, no key and no quota. That is why a
failed illustration can never block a publication.

Every image carries a visible illustration cue (style prompt + a corner label
drawn by the template), so nothing can be mistaken for a photograph of the shop.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

POLLINATIONS = "https://image.pollinations.ai/prompt/{prompt}"
GEMINI_IMAGE = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "{model}:generateContent"
)

STYLE_SUFFIX = (
    ", warm terracotta cream and dark brown palette, cozy russian cafe mood, "
    "soft light, illustrated vector art, clean shapes, no text, no letters, "
    "no watermark, vertical 9:16 composition"
)

BRAND_DIR = Path(__file__).resolve().parent.parent / "brand"
MASCOT_SVG = BRAND_DIR / "mascot.svg"


class IllustrationError(RuntimeError):
    """A safe, printable illustration error."""


class GeminiQuotaError(IllustrationError):
    """The key works but cannot generate images (quota or plan).

    Separate from a generic failure because the right reaction is different:
    a transient error is worth retrying, a quota error is not, and it must
    drop straight to the bundled library rather than a provider that draws a
    different character.
    """


@dataclass
class Image:
    path: Path
    source: str          # "pollinations" | "gemini" | "mascot"
    width: int = 0
    height: int = 0

    def __str__(self) -> str:
        return f"{self.path.name} ({self.source}, {self.width}x{self.height})"


# ── helpers ────────────────────────────────────────────────────────────────


def _ffmpeg() -> str | None:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


def _size_of(path: Path) -> tuple[int, int]:
    """Read real dimensions, not the ones in a header that may be WebP or JPEG.

    Pollinations ignores the file extension we ask for and answers with
    whatever format it prefers, so trusting a PNG header on a JPEG body
    produced nonsense values like 134217728x134221569.
    """
    try:
        from PIL import Image as PILImage

        with PILImage.open(path) as img:
            return img.size
    except Exception:
        return 0, 0


def _is_usable(path: Path, minimum_bytes: int = 8_000) -> bool:
    if not path.exists() or path.stat().st_size < minimum_bytes:
        return False
    width, height = _size_of(path)
    # A sane upper bound too: a corrupt header must not pass as a huge image.
    return 500 <= width <= 8192 and 700 <= height <= 8192


def _to_png(path: Path) -> Path:
    """Re-encode to PNG. If ffmpeg cannot, keep the original bytes as they are."""
    binary = _ffmpeg()
    if not binary:
        return path
    target = path.with_suffix(".norm.png")
    result = subprocess.run(
        [binary, "-y", "-v", "error", "-i", str(path), "-frames:v", "1", str(target)],
        capture_output=True, text=True, timeout=180, check=False,
    )
    if result.returncode == 0 and target.exists() and target.stat().st_size > 8_000:
        path.unlink(missing_ok=True)
        return target
    target.unlink(missing_ok=True)
    return path


def _seed(text: str) -> int:
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16)


# ── providers ──────────────────────────────────────────────────────────────


def from_pollinations(prompt: str, dest: Path, timeout: int = 90) -> Image | None:
    """Free tier. No key. Returns None on any failure - never raises upward."""
    query = urllib.parse.urlencode(
        {
            "width": 1080,
            "height": 1920,
            "seed": _seed(prompt),
            "model": "flux",
            "nologo": "true",
        }
    )
    url = POLLINATIONS.format(prompt=urllib.parse.quote(prompt + STYLE_SUFFIX)) + "?" + query
    dest.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "rizhiykot-autoposter"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read()
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
        return None
    if len(payload) < 20_000:
        return None
    dest.write_bytes(payload)
    # Normalise first: the provider answers with JPEG even when asked for PNG,
    # so the extension is not evidence of the format.
    normalised = _to_png(dest)
    if not _is_usable(normalised):
        normalised.unlink(missing_ok=True)
        return None
    width, height = _size_of(normalised)
    return Image(path=normalised, source="pollinations", width=width, height=height)


def from_gemini(prompt: str, dest: Path, api_key: str, model: str, timeout: int = 120,
                suffix: str = STYLE_SUFFIX, reference: Path | None = None) -> Image | None:
    """Free-tier Gemini image generation. Optional; silently skipped on failure.

    Two details make the difference between "an illustration" and "an
    illustration of *this* channel":

      * `suffix=""` when the caller already composed a full style prompt -
        appending the suffix again produced contradictory instructions;
      * `reference` sends one picture from the bundled library as a style
        anchor. Without it the model reads "storybook" loosely and returns a
        3D render with soft shading, which is a different channel's look.
    """
    if not api_key:
        return None
    url = GEMINI_IMAGE.format(model=model)
    parts: list[dict] = []
    if reference is not None and Path(reference).exists():
        import base64 as _b64
        import mimetypes as _mt

        data = Path(reference).read_bytes()
        parts.append({
            "inlineData": {
                "mimeType": _mt.guess_type(str(reference))[0] or "image/jpeg",
                "data": _b64.b64encode(data).decode(),
            }
        })
        parts.append({
            "text": "Match the drawing style of the reference picture exactly: "
                    "flat 2D vector illustration, thick clean outlines, flat "
                    "colour fills, no 3D rendering, no photorealism, no soft "
                    "shading, no gradients on the characters.\n\nScene: "
                    + prompt + suffix
        })
    else:
        parts.append({"text": prompt + suffix})
    body = json.dumps(
        {
            "contents": [{"parts": parts}],
            "generationConfig": {
                "responseModalities": ["IMAGE"],
                # Ask for the vertical frame directly. Without it the model
                # returns a square picture and the 9:16 fit crops a third of it
                # away - the cat's head is usually what goes first.
                "imageConfig": {"aspectRatio": "9:16"},
            },
        }
    ).encode()
    request = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
            "User-Agent": "rizhiykot-autoposter",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        # 429 on this API usually means the free tier has no image quota at all
        # (limit: 0), not that this minute's allowance ran out. That is worth
        # saying out loud: the caller must fall back to the library instead of
        # a worse provider, and the owner needs to know why.
        if exc.code == 429:
            raise GeminiQuotaError(
                "Gemini answered 429: the image generation quota for this key is "
                "exhausted or not included in the plan (free tier reports limit: 0 "
                "for image models)."
            ) from None
        return None
    except Exception:
        return None
    import base64

    for candidate in data.get("candidates", []):
        for part in candidate.get("content", {}).get("parts", []):
            inline = part.get("inlineData") or part.get("inline_data")
            if not inline:
                continue
            try:
                payload = base64.b64decode(inline["data"])
            except Exception:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(payload)
            if _is_usable(dest):
                width, height = _size_of(dest)
                return Image(path=dest, source="gemini", width=width, height=height)
            dest.unlink(missing_ok=True)
    return None


def from_mascot(dest: Path, width: int = 1080, height: int = 1920) -> Image:
    """Render the bundled mascot. Always available, no network, no key."""
    binary = _ffmpeg()
    if not binary:
        raise IllustrationError("ffmpeg is required to rasterise the mascot fallback")
    if not MASCOT_SVG.exists():
        raise IllustrationError(f"mascot asset is missing at {MASCOT_SVG}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [binary, "-y", "-v", "error", "-i", str(MASCOT_SVG), "-frames:v", "1", str(dest)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0 or not dest.exists():
        raise IllustrationError(f"could not rasterise the mascot: {result.stderr.strip()[:200]}")
    # normalise to the requested canvas so later stages never see a surprise size
    subprocess.run(
        [binary, "-y", "-v", "error", "-i", str(dest),
         "-vf", f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}",
         str(dest.with_suffix(".scaled.png"))],
        capture_output=True, text=True, timeout=120, check=False,
    )
    scaled = dest.with_suffix(".scaled.png")
    if scaled.exists():
        shutil.move(str(scaled), str(dest))
    width_out, height_out = _size_of(dest)
    return Image(path=dest, source="mascot", width=width_out, height=height_out)


# ── the public entry point ─────────────────────────────────────────────────


def make_image(
    prompt: str,
    dest: Path,
    *,
    pollinations_enabled: bool = True,
    gemini_key: str = "",
    gemini_model: str = "gemini-2.5-flash-image",
) -> Image:
    """Return an image, or raise only if even the mascot could not be drawn.

    The caller gets a usable file in every normal case; `source` records which
    provider actually answered, so the log tells the truth about what shipped.
    """
    if pollinations_enabled:
        image = from_pollinations(prompt, dest)
        if image:
            return image
    if gemini_key:
        image = from_gemini(prompt, dest.with_suffix(".gemini.png"), gemini_key, gemini_model)
        if image:
            return image
    return from_mascot(dest)


def availability() -> dict:
    """What a run can realistically expect, for the log."""
    return {
        "pollinations": "free, no key, rate-limited by the provider",
        "gemini": "free tier, needs RIZHIYKOT_GEMINI_API_KEY",
        "mascot": "always available (bundled SVG)",
        "ffmpeg": bool(_ffmpeg()),
    }
