"""Several shots from one illustration, plus the closing card.

The problem this solves is visible in the very first render: a Reel that sits
on a single still for twenty seconds reads as a slideshow, and viewers swipe
away at about the third second. Generating more artwork is not an option -
Pollinations (the only free, key-less provider) answers 200 once and then 402
Payment Required on the next call, so a daily unattended job cannot count on
it, and the channel rule is that the visuals stay illustrative, which rules out
stock footage.

So the shots are made from the one illustration the run already has:

    wide      the full frame, untouched
    medium    the centre crop - the subject reads larger on a phone
    detail    a tight crop on the upper subject, where the face is
    card      a drawn closing card: cream panel, CTA, handle

Different crops cut between them like camera set-ups, and because each is a
still, MoneyPrinterTurbo's Ken Burns zoom is what actually produces motion.

The closing card is drawn, not generated: a text-bearing image from a
diffusion model is usually garbled, and the handle must be perfectly legible.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

try:
    from PIL import Image, ImageDraw
except ImportError:  # pragma: no cover - Pillow is a hard dependency of the render
    Image = None  # type: ignore[assignment]

from . import carousel

# The stills are encoded at full height and then cover-cropped to the target
# aspect. A crop of a 1080x1920 frame is far smaller than that, so every shot
# is first blown up to this height and then cropped back down - otherwise the
# detail shot would be visibly soft on a phone.
SOURCE_HEIGHT = 2880

class FrameError(RuntimeError):
    """A safe, printable frame error."""


@dataclass
class Frame:
    path: Path
    shot: str            # "wide" | "medium" | "detail" | "card"
    duration: float = 0.0


def _open(path: Path) -> "Image.Image":
    if Image is None:  # pragma: no cover
        raise FrameError("Pillow is required to build the shot frames")
    with Image.open(path) as source:
        return source.convert("RGB")


def _cover_upscaled(image: "Image.Image", keep: float) -> "Image.Image":
    """Return a 9:16 crop that keeps `keep` of the frame's height.

    keep=1.0 is the whole frame. Anything below zooms in: the crop is taken
    around the visual centre of gravity of the subject, which for these
    illustrations sits slightly above the middle.
    """
    if keep >= 0.999:
        ratio = max(1080 / image.width, 1920 / image.height)
        size = (max(1080, int(image.width * ratio)), max(1920, int(image.height * ratio)))
        canvas = image.resize(size, Image.LANCZOS)
        left = (canvas.width - 1080) // 2
        top = (canvas.height - 1920) // 2
        return canvas.crop((left, top, left + 1080, top + 1920))

    # Zoom: the crop keeps `keep` of the frame height and the matching width
    # for 9:16, so no stretching happens at any zoom level.
    crop_height = image.height * keep
    crop_width = crop_height * 9 / 16
    if crop_width > image.width:            # keep cannot be honoured on a wide image
        crop_width = image.width
        crop_height = crop_width * 16 / 9
    left = (image.width - crop_width) / 2
    # 0.42 rather than 0.5: these illustrations put the subject's face above
    # the middle, and a centred crop cuts the ears off.
    top = (image.height - crop_height) * 0.42
    if top < 0:
        top = 0
    crop = image.crop((int(left), int(top), int(left + crop_width), int(top + crop_height)))
    return crop.resize((1080, 1920), Image.LANCZOS)


def build_shots(illustration: Path, out_dir: Path,
                shots: tuple[str, ...] = ("wide", "medium", "detail")) -> list[Frame]:
    """Write one PNG per shot. Order matters: it is the cut order."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    source = _open(illustration)
    if source.width < 600 or source.height < 600:
        raise FrameError(f"the illustration is too small to crop: {source.size}")

    # Normalise first so every crop below works from the same canvas.
    tall = _cover_upscaled(source, 1.0)
    if tall.height < SOURCE_HEIGHT:
        scale = SOURCE_HEIGHT / tall.height
        tall = tall.resize((int(tall.width * scale), SOURCE_HEIGHT), Image.LANCZOS)

    keep_for = {"wide": 1.0, "medium": 0.72, "detail": 0.52}
    frames: list[Frame] = []
    for shot in shots:
        if shot not in keep_for:
            raise FrameError(f"unknown shot {shot!r}")
        image = _cover_upscaled(tall, keep_for[shot])
        path = out_dir / f"shot_{len(frames) + 1}_{shot}.png"
        image.save(path, "PNG")
        frames.append(Frame(path=path, shot=shot))
    return frames


def build_end_card(out_dir: Path, cta: str, handle: str,
                   background: Path | None = None) -> Frame:
    """The closing frame: CTA and handle on a calm cream panel."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if Image is None:  # pragma: no cover
        raise FrameError("Pillow is required to build the end card")

    canvas = Image.new("RGB", (carousel.WIDTH, carousel.HEIGHT), carousel.CREAM)
    draw = ImageDraw.Draw(canvas)

    # A soft terracotta bar at the bottom echoes the shelf in the artwork and
    # gives the handle a colour of its own.
    draw.rectangle([0, carousel.HEIGHT - 300, carousel.WIDTH, carousel.HEIGHT],
                   fill=carousel.COVER_COLOR)

    font, lines = carousel._fit(cta, draw, carousel.WIDTH - carousel.MARGIN * 2,
                                700, 104, 62)
    line_height = int(font.size * 1.22)
    y = (carousel.HEIGHT - len(lines) * line_height) // 2 - 180
    for line in lines:
        draw.text((carousel.MARGIN, y), line, font=font, fill=carousel.COVER_COLOR)
        y += line_height

    handle_font = carousel._font(58)
    draw.text((carousel.MARGIN, carousel.HEIGHT - 210), handle,
              font=handle_font, fill=carousel.CREAM)

    path = out_dir / f"shot_{len(list(out_dir.glob('shot_*.png'))) + 1}_card.png"
    canvas.save(path, "PNG")
    return Frame(path=path, shot="card")


def split_script(text: str, parts: int) -> list[str]:
    """Split a script into `parts` chunks at sentence boundaries.

    Each chunk becomes one shot in the Reel, so the cut lands where the topic
    changes. Sentence boundaries are used rather than a character count,
    because cutting mid-sentence makes the picture contradict the voice.
    """
    import re

    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]
    if not sentences:
        raise FrameError("the script has no sentences to split")
    if parts < 1:
        raise FrameError("at least one part is required")
    if len(sentences) <= parts:
        # too few sentences to make every shot: pad by repeating gracefully
        chunks = sentences[:]
        while len(chunks) < parts:
            chunks.append(sentences[len(chunks) % len(sentences)])
        return chunks

    # greedy balance: aim for an equal number of sentences per chunk, letting
    # earlier chunks take one extra when it does not divide evenly
    per = len(sentences) / parts
    chunks = []
    cursor = 0
    for index in range(parts):
        remaining_parts = parts - index
        take = max(1, round((len(sentences) - cursor) / remaining_parts))
        if index == parts - 1:
            take = len(sentences) - cursor
        chunks.append(" ".join(sentences[cursor:cursor + take]))
        cursor += take
    return [c for c in chunks if c]


def clip_seconds(total_seconds: float, shots: int) -> int:
    """One clip length for every shot, in whole seconds.

    MoneyPrinterTurbo has a single `--video-clip-duration` for the whole job -
    it is a maximum per source clip, not a per-shot setting. Passing a list
    therefore does nothing except confuse the caller: in the first multi-shot
    render the plan said 7/5/4/6 and every clip still came out at the longest
    value, so the closing card existed for a fraction of a second before the
    final trim.

    Rounding up is deliberate. Undershooting makes the total shorter than the
    narration, and MPT then loops the clips - the closing card would appear
    twice. Overshooting means the last card simply loses its tail to the
    trim, which nobody notices.
    """
    if shots < 1:
        raise FrameError("at least one shot is required")
    if total_seconds <= 0:
        raise FrameError("the narration has no duration")
    # MPT needs the clips to outlast the audio by a small margin; its own
    # requirement is audio + 0.10s. Landing exactly on the audio length makes
    # it loop a whole extra clip, which showed up as a 24-second Reel on a
    # 21-second voiceover, with the first shot repeating at the end.
    needed = total_seconds + 0.6
    return max(1, int(-(-needed // shots)))             # ceil
