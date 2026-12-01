"""Carousel slides: AI illustration as a background, text drawn by code.

Why text is never asked of the image model: generated letters are frequently
garbled, and a carousel with unreadable text is worse than no carousel. The
model only supplies the illustration; Pillow draws every glyph.

Layout is fixed at 1080x1920 with generous margins so it survives Instagram's
crop and stays legible on a phone.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]

WIDTH, HEIGHT = 1080, 1920
MARGIN = 96
COVER_COLOR = (43, 26, 18)        # dark brown
CREAM = (245, 230, 211)
TERRACOTTA = (201, 123, 74)

FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
)

DISCLOSURE = "AI illustration"


class CarouselError(RuntimeError):
    """A safe, printable carousel error."""


@dataclass
class Slide:
    path: Path
    index: int
    label: str


def _font(size: int) -> "ImageFont.FreeTypeFont":
    for candidate in FONT_CANDIDATES:
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    # Pillow's built-in font: smaller and plainer, but never absent.
    return ImageFont.load_default()


def _wrap(text: str, font, draw, max_width: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        width = draw.textbbox((0, 0), trial, font=font)[2]
        if width <= max_width or not current:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def _fit(text: str, draw, max_width: int, max_height: int,
         start: int, minimum: int) -> tuple[object, list[str]]:
    size = start
    while size >= minimum:
        font = _font(size)
        lines = _wrap(text, font, draw, max_width)
        line_height = int(size * 1.25)
        if len(lines) * line_height <= max_height:
            return font, lines
        size -= 6
    font = _font(minimum)
    return font, _wrap(text, font, draw, max_width)


def _background(image_path: Path, blur: int = 0) -> "Image.Image":
    with Image.open(image_path) as source:
        canvas = source.convert("RGB")
        # cover-crop to exactly 1080x1920
        ratio = max(WIDTH / canvas.width, HEIGHT / canvas.height)
        new_size = (int(canvas.width * ratio + 0.5), int(canvas.height * ratio + 0.5))
        canvas = canvas.resize(new_size, Image.LANCZOS)
        left = (canvas.width - WIDTH) // 2
        top = (canvas.height - HEIGHT) // 2
        canvas = canvas.crop((left, top, left + WIDTH, top + HEIGHT))
    if blur:
        canvas = canvas.filter(ImageFilter.GaussianBlur(blur))
    return canvas


def _scrim(canvas: "Image.Image", top: float, bottom: float) -> "Image.Image":
    """Darken a band so text stays readable whatever the illustration does.

    The band is *measured* rather than guessed: the artwork's own brightness in
    the text area decides the strength. A pale picture gets a light veil and
    keeps its detail; a dark or busy one gets a heavy veil, because a caption
    that cannot be read is a lost post. A gradient keeps the edge invisible.
    """
    band = canvas.convert("L").crop((0, int(HEIGHT * top), WIDTH, int(HEIGHT * bottom)))
    pixels = list(band.getdata())
    mean = sum(pixels) / max(1, len(pixels))          # 0..255

    # Below ~110 the cream text already contrasts well; above ~200 it needs help.
    strength = 96 + int(max(0.0, min(1.0, (mean - 90) / 130)) * 96)
    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    band_top, band_bottom = int(HEIGHT * top), int(HEIGHT * bottom)
    for y in range(band_top, min(band_bottom, HEIGHT)):
        progress = (y - band_top) / max(1, band_bottom - band_top)
        alpha = int(strength * (1 - abs(progress - 0.5) * 0.9))
        draw.line([(0, y), (WIDTH, y)], fill=(43, 26, 18, alpha))
    return Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")


def _text_with_outline(draw, xy, text: str, font, fill=CREAM,
                       stroke=(43, 26, 18), width: int = 4) -> None:
    """Draw the caption with a hard outline.

    Seen on a real carousel: cream text on a pale window slid to unreadable.
    The scrim adapts to the artwork, but the outline is what guarantees the
    glyph edge whatever sits behind it.
    """
    draw.text(xy, text, font=font, fill=fill, stroke_width=width, stroke_fill=stroke)


def build_cover(background: Path, title: str, kicker: str, out: Path) -> Slide:
    canvas = _scrim(_background(background, blur=2), 0.10, 0.90)
    draw = ImageDraw.Draw(canvas)

    kicker_font = _font(46)
    draw.text((MARGIN, MARGIN), kicker.upper(), font=kicker_font, fill=TERRACOTTA)

    font, lines = _fit(title, draw, WIDTH - MARGIN * 2, 900, 108, 64)
    line_height = int(font.size * 1.2)
    total = len(lines) * line_height
    y = (HEIGHT - total) // 2
    for line in lines:
        _text_with_outline(draw, (MARGIN, y), line, font)
        y += line_height

    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out, "PNG")
    return Slide(path=out, index=1, label="cover")


def build_body(background: Path, text: str, number: int, total: int, out: Path) -> Slide:
    canvas = _scrim(_background(background, blur=3), 0.18, 0.86)
    draw = ImageDraw.Draw(canvas)

    counter_font = _font(42)
    draw.text((MARGIN, MARGIN), f"{number:02d} / {total:02d}", font=counter_font, fill=TERRACOTTA)

    font, lines = _fit(text, draw, WIDTH - MARGIN * 2, 820, 92, 56)
    line_height = int(font.size * 1.22)
    total_height = len(lines) * line_height
    y = (HEIGHT - total_height) // 2
    for line in lines:
        _text_with_outline(draw, (MARGIN, y), line, font)
        y += line_height

    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out, "PNG")
    return Slide(path=out, index=number, label="body")


def build_cta(background: Path, text: str, handle: str, out: Path) -> Slide:
    canvas = _scrim(_background(background, blur=4), 0.12, 0.88)
    draw = ImageDraw.Draw(canvas)

    font, lines = _fit(text, draw, WIDTH - MARGIN * 2, 620, 96, 60)
    line_height = int(font.size * 1.22)
    total = len(lines) * line_height
    y = (HEIGHT - total) // 2 - 60
    for line in lines:
        draw.text((MARGIN, y), line, font=font, fill=CREAM)
        y += line_height

    handle_font = _font(54)
    # Terracotta on a light illustration was barely legible; the handle is the
    # one thing that must stay readable, so it gets cream plus a dark outline.
    handle_y = HEIGHT - MARGIN - 120
    draw.text((MARGIN, handle_y), handle, font=handle_font, fill=CREAM,
              stroke_width=3, stroke_fill=COVER_COLOR)

    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out, "PNG")
    return Slide(path=out, index=999, label="cta")


def stamp_disclosure(slide_path: Path) -> None:
    """A small, permanent 'AI illustration' mark on every slide."""
    with Image.open(slide_path) as source:
        canvas = source.convert("RGB")
    draw = ImageDraw.Draw(canvas)
    font = _font(30)
    text = DISCLOSURE
    box = draw.textbbox((0, 0), text, font=font)
    width = box[2] - box[0]
    x = WIDTH - MARGIN - width
    y = HEIGHT - MARGIN - 40
    draw.rectangle([x - 14, y - 10, x + width + 14, y + 38], fill=(43, 26, 18))
    draw.text((x, y), text, font=font, fill=CREAM)
    canvas.save(slide_path, "PNG")


def build_carousel(
    background: Path,
    title: str,
    kicker: str,
    slides_text: list[str],
    cta: str,
    handle: str,
    out_dir: Path,
    backgrounds: list[Path] | None = None,
) -> list[Slide]:
    """Cover + body slides + CTA. Text comes from code, never from the model.

    `backgrounds`, when given, is one picture per slide (cover, each body
    slide, closing slide). A single shared background made every slide look
    identical, which is the opposite of a carousel: each slide has its own
    text, so each slide gets its own picture.
    """
    if Image is None:
        raise CarouselError("Pillow is required to build carousel slides")
    # Instagram allows 2-10 slides. The product rule is 5-7 *including* the
    # cover and the closing slide, so 3-5 body texts. The counter used to show
    # "03 / 07" on an 8-slide post because the cover was left out of the total.
    total = len(slides_text) + 2
    if not 5 <= total <= 7:
        raise CarouselError(
            f"a carousel needs 5-7 slides including cover and closing slide; "
            f"{len(slides_text)} body slides would make {total}"
        )
    out_dir.mkdir(parents=True, exist_ok=True)
    if backgrounds:
        if len(backgrounds) != total:
            raise CarouselError(
                f"expected {total} background pictures for {total} slides, "
                f"got {len(backgrounds)}"
            )
        pictures = [Path(p) for p in backgrounds]
    else:
        pictures = [Path(background)] * total

    slides = [build_cover(pictures[0], title, kicker, out_dir / "slide_01.png")]
    for i, text in enumerate(slides_text, start=2):
        slides.append(
            build_body(pictures[i - 1], text, i, total, out_dir / f"slide_{i:02d}.png")
        )
    slides.append(
        build_cta(pictures[total - 1], cta, handle, out_dir / f"slide_{total:02d}.png")
    )
    for slide in slides:
        stamp_disclosure(slide.path)
    return slides
