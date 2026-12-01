"""Generated artwork, with the honesty the provider forces on us.

Measurements first, because they decide the design. The only image service that
works without an API key is Pollinations. In this environment it answers like
this (30 probes, three days apart, same network):

    200 OK      2 of 10 requests   -> a usable JPEG
    402         6 of 10            -> "Payment Required", but it is a rate
                                      limit: the identical request succeeds
                                      again a few seconds later
    503 Bad GW  rare               -> retry

The images it does return carry a "pollinations.ai" caption in the bottom
strip, and it draws a slightly different cat every time - the collar, the bell
and the palette drift. So this module does three things:

  1. retries with backoff until the quota window opens (it does, every time),
  2. crops the caption strip off, because a watermark on a published Reel is
     not acceptable,
  3. falls back to the bundled library picture for any slot it could not fill.

The fallback is not a compromise for its own sake: a Reel with four generated
scenes and one library scene still publishes, while a Reel waiting for an
image that never arrives does not. `build_*` therefore always returns a usable
picture for every slot.
"""
from __future__ import annotations

import random
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]

from . import illustrations, library

ENDPOINT = "https://image.pollinations.ai/prompt/{prompt}"
GEMINI_MODEL = "gemini-2.5-flash-image"
WIDTH, HEIGHT = 1080, 1920

# The caption sits in the bottom ~5% of the frame. Cropping 8% off the bottom
# and re-fitting to 9:16 removes it without visibly changing the composition.
CAPTION_CROP = 0.08

# Everything the model must be told on every request, or the style drifts.
# The cat must be *in* every frame: on the first generated Reel two shots came
# back as empty rooms, because the scene description ("a cosy cafe interior")
# dominated and the character was never mentioned. The subject therefore comes
# first and the scene second, in this exact order, on every request.
STYLE = (
    "A PLUMP GINGER TABBY CAT WITH A RED COLLAR AND A SMALL GOLDEN BELL, "
    "clearly visible and prominent in the frame, sitting or standing at the "
    "centre of the scene. Setting: warm terracotta walls, cream and dark brown "
    "palette, hanging warm bulbs, cozy russian cafe. "
    # The style clause is deliberately blunt and lists what to avoid: with a
    # short "storybook art" the model returned a soft 3D render with blurred
    # shading, and a set built that way does not match the bundled pictures at
    # all. Seen on a real frame, not assumed.
    "FLAT 2D VECTOR ILLUSTRATION, thick clean uniform outlines, flat solid "
    "colour fills, hard-edged cel shading, drawn by hand in a storybook style. "
    "NOT 3D, not a render, no photorealism, no depth of field, no soft "
    "gradients, no lens blur, no glossy plastic surfaces, no photo textures. "
    "Cream and terracotta palette, warm even light, no text, no letters, "
    "no watermark, vertical 9:16 composition"
)

# One bundled picture is sent alongside the prompt as a style anchor. The
# model copies the *treatment* far more reliably from an image than from words,
# and this is the only way to keep generated art next to library art without a
# visible seam in one carousel.
STYLE_ANCHOR = Path(__file__).resolve().parent.parent / "brand" / "scenes" / "counter.jpg"

DEFAULT_ATTEMPTS = 5
BACKOFF = (0, 4, 10, 20, 35)          # seconds between attempts


class GenerateError(RuntimeError):
    """A safe, printable generation error."""


def _log(message: str) -> None:
    print(message, flush=True)


@dataclass
class Generated:
    path: Path
    prompt: str
    source: str                       # "generated" | "library"
    attempts: int = 0


def _request(url: str, timeout: int) -> bytes | None:
    """One attempt. None means 'try again', and only for retryable failures."""
    request = urllib.request.Request(
        url, headers={"User-Agent": "rizhiykot-autoposter"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        # 402 is the rate limiter, not a bill: the same request succeeds later.
        if exc.code in (402, 403, 429, 500, 502, 503, 504):
            return None
        raise GenerateError(f"the image service refused the request: HTTP {exc.code}")
    except (urllib.error.URLError, TimeoutError, OSError):
        return None


def _strip_caption(raw: Path, target: Path) -> bool:
    """Crop the caption strip and normalise to 1080x1920. False if unusable."""
    if Image is None:  # pragma: no cover
        return False
    try:
        with Image.open(raw) as image:
            image = image.convert("RGB")
            keep = int(image.height * (1 - CAPTION_CROP))
            image = image.crop((0, 0, image.width, keep))
            # cover-crop to the target aspect so nothing is stretched
            ratio = max(WIDTH / image.width, HEIGHT / image.height)
            size = (int(image.width * ratio + 0.5), int(image.height * ratio + 0.5))
            image = image.resize(size, Image.LANCZOS)
            left = (image.width - WIDTH) // 2
            top = (image.height - HEIGHT) // 2
            image = image.crop((left, top, left + WIDTH, top + HEIGHT))
            target.parent.mkdir(parents=True, exist_ok=True)
            image.save(target, "PNG")
    except Exception:
        return False
    # The size gate belongs to the download, not here: a valid but very flat
    # illustration compresses to a few kilobytes and is still perfectly usable.
    return target.exists() and target.stat().st_size > 2_000


def generate(prompt: str, dest: Path, *, attempts: int = DEFAULT_ATTEMPTS,
             timeout: int = 150, budget: float | None = None) -> Generated | None:
    """One picture. Returns None when the service never cooperated."""
    started = time.time()
    dest = Path(dest)
    query = urllib.parse.urlencode(
        {"width": WIDTH, "height": HEIGHT, "seed": random.randint(1, 10**9),
         "nologo": "true", "model": "flux"}
    )
    # The full style clause goes to this provider too. It used to get a short
    # suffix from illustrations.py while Gemini got the long one, and the
    # difference was visible on a real Reel: Pollinations drew a soft 3D
    # render with depth of field, which does not sit next to the flat vector
    # pictures the library and Gemini produce.
    url = ENDPOINT.format(prompt=urllib.parse.quote(f"{STYLE}. Scene: {prompt}")) + "?" + query

    for index in range(max(1, attempts)):
        if budget is not None and time.time() - started > budget:
            return None
        if index:
            delay = BACKOFF[min(index, len(BACKOFF) - 1)]
            # jitter so two parallel posts do not retry in lockstep
            time.sleep(delay + random.uniform(0, 2.5))
        payload = _request(url, timeout)
        if not payload or len(payload) < 15_000:
            continue
        raw = dest.with_suffix(".raw.jpg")
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_bytes(payload)
        if _strip_caption(raw, dest):
            raw.unlink(missing_ok=True)
            return Generated(path=dest, prompt=prompt, source="generated",
                             attempts=index + 1)
        raw.unlink(missing_ok=True)
    return None


def from_gemini(prompt: str, dest: Path, api_key: str,
                model: str = GEMINI_MODEL, attempts: int = 3) -> Generated | None:
    """Owner's key: the only route that reliably yields a clean, on-style image.

    The free key-less provider rate-limits to roughly one in three requests and
    its output drifts in style; this one returns a proper illustration with no
    caption strip. It is used first when the key is present.
    """
    if not api_key:
        return None
    for index in range(max(1, attempts)):
        if index:
            time.sleep(BACKOFF[min(index, len(BACKOFF) - 1)])
        try:
            image = illustrations.from_gemini(f"{STYLE}. Scene: {prompt}", dest,
                                              api_key=api_key, model=model,
                                              suffix="", reference=STYLE_ANCHOR)
        except illustrations.GeminiQuotaError as exc:
            # Retrying a zero quota is just a slower way to fail, and the
            # caller needs to hear it so it does not quietly hand the post to a
            # provider that draws a different cat.
            _log(f"  gemini: {exc} Falling back to the bundled library.")
            raise
        if image is not None:
            # normalise and crop any bottom strip for consistency
            if _strip_caption(dest, dest.with_suffix(".norm.png")):
                dest.with_suffix(".norm.png").replace(dest)
            return Generated(path=dest, prompt=prompt, source="gemini",
                             attempts=index + 1)
    return None


def _fallback(text: str, dest: Path, used: set[str]) -> Generated:
    """The library picture for a slot the service would not fill."""
    shot = library.pick(text, used=used)
    used.add(shot.key)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(shot.path) as image:            # normalise to PNG
        image.convert("RGB").save(dest, "PNG")
    return Generated(path=dest, prompt=text, source="library")


def build_set(prompts: list[str], out_dir: Path, *, prefix: str = "",
              attempts: int = DEFAULT_ATTEMPTS,
              budget: float | None = 420.0,
              gemini_key: str = "", gemini_model: str = GEMINI_MODEL,
              mode: str = "auto") -> list[Generated]:
    """One picture per prompt, in order. Never returns a gap.

    The budget is the whole post: an unattended morning job gets roughly
    seven minutes of generation before it stops trying and leans on the
    library, so a bad provider day delays the post instead of losing it.

    `mode="library"` skips generation and uses the bundled pictures. It exists
    because the key-less provider is not good enough to be an automatic
    default: on two probes it drew a doll in a bonnet instead of the cat, and
    an empty corridor. A wrong cat on every slide is worse than a fixed set of
    on-style pictures, so the caller has to opt into that trade.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[Generated] = []
    used: set[str] = set()
    quota_exhausted = False
    started = time.time()
    for index, prompt in enumerate(prompts, start=1):
        remaining = None if budget is None else max(15.0, budget - (time.time() - started))
        target = out_dir / f"{prefix}{index:02d}.png"
        if mode == "library" or quota_exhausted:
            results.append(_fallback(prompt, target, used))
            continue
        try:
            made = from_gemini(prompt, target, gemini_key, model=gemini_model)
        except illustrations.GeminiQuotaError:
            # The key cannot draw. Every remaining slide goes to the library:
            # the key-less provider is not a stand-in for this, it draws a
            # different character. One log line, not seven.
            quota_exhausted = True
            results.append(_fallback(prompt, target, used))
            continue
        if made is None and mode == "auto":
            made = generate(prompt, target, attempts=attempts, budget=remaining)
        if made is None:
            made = _fallback(prompt, target, used)
        results.append(made)
    return results


def availability() -> dict:
    """What a run can expect, for the log."""
    return {
        "gemini": "first choice when RIZHIYKOT_GEMINI_API_KEY is set",
        "pollinations": "no key needed, rate-limited: roughly 1 in 3 requests",
        "library": f"{len(library.available())} pictures bundled as fallback",
        "caption": f"bottom {int(CAPTION_CROP * 100)}% cropped off generated art",
    }
