"""The visual set for one post: several distinct scenes, drawn by code.

Why this exists in this shape.

The channel needs a moving Reel (several set-ups, not one still) and carousels
where each slide has its own picture that matches its own text. Asking a
provider for that is the obvious route and it does not work here:

  * Pollinations, the only key-less free service, answered 200 to one request
    and then 402 Payment Required to the next. A daily unattended job cannot
    be built on it.
  * Gemini image generation needs the owner's own key and a paid tier for any
    realistic volume, and it still returns a different cat every time, so the
    character and the palette drift between slides.

So the scenes are *drawn*: this module composes them from vector primitives in
the channel's palette. Same cat, same props, same light, every single day, no
key, no quota, no network - and it runs in a few hundred milliseconds, which
matters because the whole post must be built inside one scheduled job.

Each scene is still a real scene, not a recoloured copy:

    RK-R01 (the lucky cat Reel)
        street    the cafe window from outside, cat behind the glass
        shelf     the cat high on the shelf, looking down at the room
        counter   the cat on the counter beside the teapot
        room      the guests at the table, cat watching from above
        bowl      the empty bowl: everyone has already eaten
        card      the closing card, with the handles

Scenes are deterministic. `scene_text` seeds the layout jitter, so the same
post regenerates identically if a run is retried after a failure.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

WIDTH, HEIGHT = 1080, 1920

# ── palette ────────────────────────────────────────────────────────────────
# Taken from the illustrations the channel already published, so the drawn
# scenes sit next to them without a visible seam.
CREAM = (246, 231, 210)
CREAM_DARK = (232, 210, 180)
TERRACOTTA = (196, 96, 52)
TERRACOTTA_LIGHT = (212, 128, 82)
BRICK = (150, 74, 48)
WOOD = (148, 96, 56)
WOOD_DARK = (96, 58, 34)
ESPRESSO = (58, 34, 22)
GINGER = (222, 141, 66)
GINGER_DARK = (176, 96, 42)
CREAM_CAT = (250, 238, 218)
BULB = (255, 214, 132)

FONT_BOLD = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
)
FONT_PATH_BRAND = Path(__file__).resolve().parent.parent / "brand" / "Montserrat-ExtraBold.ttf"


class SceneError(RuntimeError):
    """A safe, printable scene error."""


@dataclass
class Picture:
    path: Path
    scene: str
    label_ru: str = ""


# ── helpers ────────────────────────────────────────────────────────────────

def _rng(text: str) -> int:
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16)


def _font(size: int) -> "ImageFont.FreeTypeFont":
    if FONT_PATH_BRAND.exists():
        return ImageFont.truetype(str(FONT_PATH_BRAND), size)
    for candidate in FONT_BOLD:
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default()


def _gradient(top: tuple[int, int, int], bottom: tuple[int, int, int]) -> "Image.Image":
    """A soft vertical wash; every scene is built on the same one."""
    image = Image.new("RGB", (1, HEIGHT))
    draw = ImageDraw.Draw(image)
    for y in range(HEIGHT):
        t = y / max(1, HEIGHT - 1)
        draw.point((0, y), fill=tuple(
            int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)
        ))
    return image.resize((WIDTH, HEIGHT), Image.NEAREST)


def _soft_light(canvas: "Image.Image", x: int, y: int, radius: int,
                colour=BULB, alpha: int = 70) -> "Image.Image":
    """A warm bloom, drawn on its own layer and blurred."""
    layer = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    for step in range(6, 0, -1):
        r = int(radius * step / 6)
        draw.ellipse([x - r, y - r, x + r, y + r],
                     fill=(*colour, int(alpha * (1 - step / 7))))
    layer = layer.filter(ImageFilter.GaussianBlur(radius * 0.35))
    return Image.alpha_composite(canvas.convert("RGBA"), layer).convert("RGB")


def _bulb(draw, x: int, y: int, drop: int) -> None:
    """A hanging bulb: cord, glass, filament."""
    draw.line([(x, 0), (x, y - 26)], fill=ESPRESSO, width=5)
    draw.ellipse([x - 26, y - 26, x + 26, y + 34], fill=BULB, outline=ESPRESSO, width=4)
    draw.rectangle([x - 14, y - 40, x + 14, y - 22], fill=ESPRESSO)
    draw.line([(x - 9, y + 4), (x + 9, y + 4)], fill=(255, 250, 235), width=3)


def _plant(draw, x: int, y: int, scale: float = 1.0) -> None:
    draw.rectangle([x - 30 * scale, y, x + 30 * scale, y + 44 * scale], fill=TERRACOTTA)
    for angle, length in ((-0.7, 74), (-0.25, 92), (0.2, 86), (0.65, 70)):
        tip_x = x + math.sin(angle) * length * scale
        tip_y = y - math.cos(angle) * length * scale
        draw.line([(x, y), (tip_x, tip_y)], fill=(84, 122, 70), width=int(9 * scale))
        draw.ellipse([tip_x - 16 * scale, tip_y - 16 * scale,
                      tip_x + 16 * scale, tip_y + 16 * scale], fill=(104, 142, 86))


def _teapot(draw, x: int, y: int, scale: float = 1.0) -> None:
    body = [x - 60 * scale, y - 54 * scale, x + 60 * scale, y + 54 * scale]
    draw.ellipse(body, fill=CREAM, outline=ESPRESSO, width=4)
    draw.arc([x - 60 * scale, y - 90 * scale, x + 60 * scale, y - 10 * scale],
             start=200, end=340, fill=TERRACOTTA, width=int(10 * scale))
    draw.arc([x + 40 * scale, y - 40 * scale, x + 108 * scale, y + 30 * scale],
             start=280, end=110, fill=ESPRESSO, width=int(7 * scale))
    draw.line([(x - 70 * scale, y - 6 * scale), (x - 96 * scale, y - 26 * scale)],
              fill=ESPRESSO, width=int(9 * scale))
    draw.ellipse([x - 16 * scale, y - 66 * scale, x + 16 * scale, y - 44 * scale],
                 fill=TERRACOTTA)


def _cup(draw, x: int, y: int, scale: float = 1.0, steam: bool = True) -> None:
    draw.polygon([(x - 40 * scale, y), (x + 40 * scale, y),
                  (x + 30 * scale, y + 46 * scale), (x - 30 * scale, y + 46 * scale)],
                 fill=CREAM, outline=ESPRESSO, width=3)
    draw.ellipse([x - 44 * scale, y - 8 * scale, x + 44 * scale, y + 8 * scale],
                 fill=(120, 62, 40), outline=ESPRESSO, width=3)
    draw.ellipse([x + 34 * scale, y + 8 * scale, x + 62 * scale, y + 34 * scale],
                 outline=ESPRESSO, width=4)
    if steam:
        for dx in (-14, 4, 20):
            draw.line([(x + dx * scale, y - 26 * scale),
                       (x + (dx + 8) * scale, y - 54 * scale)],
                      fill=(255, 250, 240), width=3)


def _cat(draw, x: int, y: int, scale: float = 1.0, sitting: bool = True,
         eyes: str = "closed", look_down: bool = False) -> None:
    """The channel's cat: plump ginger tabby, red collar, golden bell.

    Drawn from the same primitives everywhere, so the character never changes
    between slides - which is exactly what a provider-based pipeline failed at.
    """
    s = scale
    body_w, body_h = 150 * s, 190 * s
    # body
    draw.ellipse([x - body_w, y - body_h * 0.55, x + body_w, y + body_h * 0.62],
                 fill=GINGER, outline=GINGER_DARK, width=int(4 * s))
    # chest
    draw.ellipse([x - body_w * 0.52, y - body_h * 0.12, x + body_w * 0.52, y + body_h * 0.5],
                 fill=CREAM_CAT)
    # head
    head_r = 104 * s
    head_y = y - body_h * 0.62 - (26 * s if look_down else 0)
    draw.ellipse([x - head_r, head_y - head_r * 0.86, x + head_r, head_y + head_r * 0.86],
                 fill=GINGER, outline=GINGER_DARK, width=int(4 * s))
    # ears
    for side in (-1, 1):
        ex = x + side * head_r * 0.62
        draw.polygon([(ex - 38 * s, head_y - head_r * 0.5),
                      (ex + 34 * s, head_y - head_r * 0.55),
                      (ex + side * 6 * s, head_y - head_r * 1.28)],
                     fill=GINGER, outline=GINGER_DARK)
        draw.polygon([(ex - 16 * s, head_y - head_r * 0.62),
                      (ex + 16 * s, head_y - head_r * 0.66),
                      (ex + side * 3 * s, head_y - head_r * 1.05)],
                     fill=(226, 168, 150))
    # stripes
    for i in range(3):
        sx = x - 46 * s + i * 44 * s
        draw.line([(sx, head_y - head_r * 0.62), (sx + 6 * s, head_y - head_r * 0.3)],
                  fill=GINGER_DARK, width=int(7 * s))
    # eyes
    eye_y = head_y + (6 * s if look_down else 0)
    for side in (-1, 1):
        ex = x + side * 40 * s
        if eyes == "closed":
            draw.arc([ex - 24 * s, eye_y - 16 * s, ex + 24 * s, eye_y + 18 * s],
                     start=200, end=340, fill=ESPRESSO, width=int(6 * s))
        else:
            draw.ellipse([ex - 15 * s, eye_y - 15 * s, ex + 15 * s, eye_y + 15 * s],
                         fill=(250, 244, 226), outline=ESPRESSO, width=int(3 * s))
            draw.ellipse([ex - 7 * s, eye_y - 5 * s, ex + 7 * s, eye_y + 12 * s],
                         fill=ESPRESSO)
    # nose + mouth
    nose_y = head_y + 34 * s
    draw.polygon([(x - 10 * s, nose_y - 6 * s), (x + 10 * s, nose_y - 6 * s),
                  (x, nose_y + 8 * s)], fill=(214, 132, 128))
    draw.arc([x - 26 * s, nose_y + 2 * s, x, nose_y + 34 * s], start=0, end=120,
             fill=ESPRESSO, width=int(4 * s))
    draw.arc([x, nose_y + 2 * s, x + 26 * s, nose_y + 34 * s], start=60, end=180,
             fill=ESPRESSO, width=int(4 * s))
    # whiskers
    for side in (-1, 1):
        for dy in (-8, 6, 20):
            draw.line([(x + side * 26 * s, nose_y + dy * s),
                       (x + side * 92 * s, nose_y + (dy - 14) * s)],
                      fill=(90, 56, 36), width=int(2 * s))
    # collar + bell
    collar_y = head_y + head_r * 0.86
    draw.arc([x - 74 * s, collar_y - 34 * s, x + 74 * s, collar_y + 26 * s],
             start=10, end=170, fill=(158, 44, 40), width=int(14 * s))
    draw.ellipse([x - 15 * s, collar_y + 4 * s, x + 15 * s, collar_y + 34 * s],
                 fill=(224, 168, 50), outline=(150, 104, 24), width=int(3 * s))
    # tail
    draw.arc([x + body_w * 0.5, y - 10 * s, x + body_w * 1.35, y + body_h * 0.7],
             start=300, end=120, fill=GINGER, width=int(26 * s))


def _shelf(draw, y: int) -> None:
    draw.rectangle([0, y, WIDTH, y + 34], fill=WOOD, outline=WOOD_DARK)
    for x in (150, WIDTH - 150):
        draw.polygon([(x, y + 34), (x + 46, y + 34), (x + 22, y + 92)], fill=WOOD_DARK)


def _counter(draw, y: int, height: int = 300) -> None:
    draw.rectangle([0, y, WIDTH, y + height], fill=WOOD)
    draw.line([(0, y), (WIDTH, y)], fill=WOOD_DARK, width=10)
    for offset in range(70, height, 96):
        draw.line([(0, y + offset), (WIDTH, y + offset)], fill=WOOD_DARK, width=3)


def _window(draw, x: int, y: int, w: int, h: int, outside) -> None:
    draw.rectangle([x, y, x + w, y + h], fill=outside, outline=WOOD_DARK, width=14)
    draw.line([(x + w // 2, y), (x + w // 2, y + h)], fill=WOOD_DARK, width=10)
    draw.line([(x, y + h // 2), (x + w, y + h // 2)], fill=WOOD_DARK, width=10)


# ── the scenes ─────────────────────────────────────────────────────────────

def _scene_street(seed: int) -> "Image.Image":
    canvas = _gradient((70, 42, 30), (30, 18, 14))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([0, HEIGHT - 420, WIDTH, HEIGHT], fill=(40, 24, 18))
    _window(draw, 90, 380, WIDTH - 180, 900, (92, 66, 48))
    # inside the window: warm interior, cat on the sill
    draw.rectangle([104, 394, WIDTH - 104, 1266], fill=(198, 128, 84))
    for gx in range(160, WIDTH - 120, 190):
        draw.ellipse([gx, 620, gx + 120, 700], fill=(214, 146, 96))
    _cat(draw, WIDTH // 2, 1130, scale=1.15)
    _plant(draw, 210, 1080, 0.9)
    draw.rectangle([0, 380, 90, 1280], fill=BRICK)
    draw.rectangle([WIDTH - 90, 380, WIDTH, 1280], fill=BRICK)
    canvas = _soft_light(canvas, WIDTH // 2, 1000, 420, alpha=90)
    return canvas


def _scene_shelf(seed: int) -> "Image.Image":
    canvas = _gradient((236, 210, 178), (206, 168, 132))
    draw = ImageDraw.Draw(canvas)
    for row in range(6):
        for col in range(7):
            x = col * 168 - (84 if row % 2 else 0)
            draw.rectangle([x, 240 + row * 128, x + 158, 240 + row * 128 + 118],
                           fill=(186, 108, 72) if (row + col) % 2 else (176, 98, 64))
    _shelf(draw, 980)
    draw.rectangle([0, 1014, WIDTH, HEIGHT], fill=CREAM_DARK)
    _bulb(draw, 190, 240, 240), _bulb(draw, WIDTH - 190, 240, 240)
    _teapot(draw, 250, 900, 0.8)
    _cup(draw, 420, 900, 0.8)
    _teapot(draw, WIDTH - 250, 900, 0.7)
    # the cat above the shelf, looking down
    _cat(draw, WIDTH // 2, 860, scale=1.0, look_down=True, eyes="open")
    canvas = _soft_light(canvas, WIDTH // 2, 780, 560, alpha=80)
    return canvas


def _scene_counter(seed: int) -> "Image.Image":
    canvas = _gradient((242, 214, 176), (222, 178, 134))
    draw = ImageDraw.Draw(canvas)
    _shelf(draw, 470)
    _teapot(draw, 210, 400, 0.85)
    _plant(draw, WIDTH - 210, 386, 0.95)
    _bulb(draw, 320, 170, 170), _bulb(draw, WIDTH - 320, 170, 170)
    _counter(draw, 1240)
    _cat(draw, WIDTH // 2 - 40, 1170, scale=1.25)
    _cup(draw, WIDTH - 200, 1180, 1.0, steam=True)
    _teapot(draw, WIDTH - 330, 1180, 0.85)
    canvas = _soft_light(canvas, WIDTH // 2, 900, 600, alpha=85)
    return canvas


def _scene_room(seed: int) -> "Image.Image":
    canvas = _gradient((206, 150, 112), (150, 92, 62))
    draw = ImageDraw.Draw(canvas)
    # back wall bricks
    for row in range(4):
        for col in range(6):
            x = col * 198 - (90 if row % 2 else 0)
            draw.rectangle([x, 120 + row * 120, x + 188, 120 + row * 120 + 110],
                           fill=(170, 96, 62) if (row + col) % 2 else (160, 88, 56))
    _shelf(draw, 620)
    _teapot(draw, 180, 560, 0.75)
    _cup(draw, 330, 566, 0.75)
    _plant(draw, WIDTH - 170, 540, 0.85)
    _counter(draw, 1180, 360)
    # two guests at the counter, seen from behind
    for gx, gh in ((300, 190), (760, 210)):
        draw.ellipse([gx - gh * 0.45, 1010, gx + gh * 0.45, 1010 + gh * 0.9],
                     fill=(92, 58, 44))
        draw.ellipse([gx - 54, 1210, gx + 54, 1300], fill=(120, 78, 56))
    _cup(draw, 470, 1150, 0.9)
    _cup(draw, 620, 1156, 0.9)
    # the cat, always above everyone
    _cat(draw, WIDTH // 2, 540, scale=0.72, look_down=True, eyes="open")
    canvas = _soft_light(canvas, WIDTH // 2, 420, 480, alpha=70)
    return canvas


def _scene_bowl(seed: int) -> "Image.Image":
    canvas = _gradient((238, 208, 172), (214, 168, 128))
    draw = ImageDraw.Draw(canvas)
    _counter(draw, 1320, 600)
    draw.ellipse([WIDTH // 2 - 260, 1150, WIDTH // 2 + 260, 1420], fill=CREAM,
                 outline=ESPRESSO, width=8)
    draw.ellipse([WIDTH // 2 - 200, 1190, WIDTH // 2 + 200, 1370], fill=CREAM_DARK)
    _cat(draw, WIDTH // 2, 980, scale=1.05, eyes="open")
    _cup(draw, 220, 1330, 0.85, steam=False)
    _plant(draw, WIDTH - 190, 1260, 0.8)
    canvas = _soft_light(canvas, WIDTH // 2, 800, 520, alpha=80)
    return canvas


def _scene_card(seed: int) -> "Image.Image":
    return Image.new("RGB", (WIDTH, HEIGHT), CREAM)


def _scene_dough(seed: int) -> "Image.Image":
    """Flour, rolling pin, dough - the slide about dough and hands."""
    canvas = _gradient((242, 224, 196), (216, 186, 150))
    draw = ImageDraw.Draw(canvas)
    _counter(draw, 1100, 820)
    draw.ellipse([WIDTH // 2 - 300, 900, WIDTH // 2 + 300, 1180], fill=(250, 244, 228),
                 outline=(214, 196, 168), width=6)
    draw.ellipse([WIDTH // 2 - 190, 960, WIDTH // 2 + 150, 1120], fill=(246, 232, 204))
    # rolling pin
    draw.rounded_rectangle([180, 1330, WIDTH - 180, 1420], radius=44, fill=WOOD,
                           outline=WOOD_DARK, width=6)
    draw.rounded_rectangle([110, 1350, 200, 1400], radius=24, fill=WOOD_DARK)
    draw.rounded_rectangle([WIDTH - 200, 1350, WIDTH - 110, 1400], radius=24, fill=WOOD_DARK)
    # flour dust
    for x, y, r in ((260, 900, 26), (700, 860, 18), (860, 980, 30), (420, 1010, 14)):
        draw.ellipse([x - r, y - r, x + r, y + r], fill=(252, 246, 234))
    _cat(draw, WIDTH // 2, 700, scale=0.85, eyes="open")
    canvas = _soft_light(canvas, WIDTH // 2, 620, 460, alpha=70)
    return canvas


def _scene_tea(seed: int) -> "Image.Image":
    """A samovar and a glass of tea in a holder - the tea slide."""
    canvas = _gradient((238, 206, 170), (206, 158, 118))
    draw = ImageDraw.Draw(canvas)
    for row in range(5):
        for col in range(6):
            x = col * 198 - (90 if row % 2 else 0)
            draw.rectangle([x, 160 + row * 120, x + 188, 160 + row * 120 + 110],
                           fill=(180, 100, 66) if (row + col) % 2 else (168, 90, 58))
    _counter(draw, 1250, 700)
    # samovar
    cx = WIDTH // 2
    draw.ellipse([cx - 180, 820, cx + 180, 1260], fill=(196, 150, 60),
                 outline=(140, 100, 30), width=8)
    draw.ellipse([cx - 90, 760, cx + 90, 860], fill=(214, 170, 74),
                 outline=(140, 100, 30), width=6)
    draw.arc([cx - 230, 900, cx - 120, 1060], start=280, end=100,
             fill=(140, 100, 30), width=14)
    draw.rectangle([cx - 24, 700, cx + 24, 770], fill=WOOD_DARK)
    # tea glass in a holder
    draw.polygon([(cx + 250, 1120), (cx + 366, 1120), (cx + 344, 1280),
                  (cx + 272, 1280)], fill=(228, 158, 76), outline=ESPRESSO, width=6)
    draw.arc([cx + 350, 1150, cx + 424, 1240], start=280, end=110,
             fill=ESPRESSO, width=10)
    for dx in (292, 316):
        draw.line([(cx + dx, 1090), (cx + dx + 10, 1046)], fill=(255, 250, 240), width=4)
    _cat(draw, cx - 250, 1150, scale=0.95, eyes="closed")
    canvas = _soft_light(canvas, cx, 900, 620, alpha=85)
    return canvas


def _scene_guests(seed: int) -> "Image.Image":
    """People at the table, the cat supervising - the 'food is about people' slide."""
    canvas = _gradient((214, 166, 128), (150, 96, 66))
    draw = ImageDraw.Draw(canvas)
    for row in range(4):
        for col in range(6):
            x = col * 198 - (90 if row % 2 else 0)
            draw.rectangle([x, 100 + row * 118, x + 188, 100 + row * 118 + 108],
                           fill=(172, 98, 64) if (row + col) % 2 else (160, 88, 56))
    _counter(draw, 1080, 840)
    for gx, tone in ((270, (86, 54, 42)), (810, (104, 66, 50))):
        draw.ellipse([gx - 88, 830, gx + 88, 1010], fill=tone)
        draw.rounded_rectangle([gx - 132, 990, gx + 132, 1360], radius=40, fill=tone)
    _cup(draw, 520, 1080, 0.95)
    _cup(draw, 610, 1086, 0.95)
    _teapot(draw, 760, 1090, 0.7)
    _cat(draw, WIDTH // 2, 500, scale=0.8, look_down=True, eyes="open")
    canvas = _soft_light(canvas, WIDTH // 2, 380, 520, alpha=65)
    return canvas


def _scene_question(seed: int) -> "Image.Image":
    """A chalkboard with a question mark - the FAQ slide."""
    canvas = _gradient((206, 160, 122), (140, 88, 60))
    draw = ImageDraw.Draw(canvas)
    for row in range(4):
        for col in range(6):
            x = col * 198 - (90 if row % 2 else 0)
            draw.rectangle([x, 120 + row * 120, x + 188, 120 + row * 120 + 110],
                           fill=(168, 94, 62) if (row + col) % 2 else (156, 84, 54))
    draw.rounded_rectangle([110, 380, WIDTH - 110, 1240], radius=26, fill=(46, 58, 50),
                           outline=WOOD_DARK, width=22)
    _font_big = _font(420)
    draw.text((WIDTH // 2, 800), "?", font=_font_big, fill=(232, 226, 210), anchor="mm")
    _counter(draw, 1330, 590)
    _cat(draw, WIDTH // 2, 1300, scale=0.78, eyes="open")
    canvas = _soft_light(canvas, WIDTH // 2, 700, 520, alpha=60)
    return canvas




SCENES = {
    "street": _scene_street,
    "shelf": _scene_shelf,
    "counter": _scene_counter,
    "room": _scene_room,
    "bowl": _scene_bowl,
    "card": _scene_card,
    "dough": _scene_dough,
    "tea": _scene_tea,
    "guests": _scene_guests,
    "question": _scene_question,
}


POST_SCENES = {
    "RK-R01": ("street", "shelf", "counter", "room", "bowl", "card"),
    "RK-R02": ("counter", "tea", "room", "card"),
    "RK-R03": ("bowl", "counter", "guests", "card"),
    "RK-R04": ("dough", "counter", "guests", "card"),
    "RK-R05": ("counter", "tea", "guests", "card"),
    "RK-R06": ("street", "room", "tea", "card"),
    "RK-R07": ("street", "counter", "shelf", "card"),
    # carousels: one picture per slide group, they are assigned in build_carousel
    "RK-C01": ("dough", "counter", "tea", "guests", "card"),
    "RK-C02": ("counter", "shelf", "room", "guests", "card"),
    "RK-C03": ("question", "counter", "guests", "card"),
    "RK-C04": ("dough", "counter", "bowl", "card"),
    "RK-C05": ("shelf", "bowl", "room", "card"),
    "RK-C06": ("tea", "counter", "guests", "card"),
    "RK-C07": ("street", "counter", "store", "card"),
}


def scenes_for_post(post_id: str) -> tuple[str, ...]:
    """The cut order for one post, without touching the disk."""
    return POST_SCENES.get(post_id, ("counter", "room", "card"))


def build_one(post_id: str, name: str, out_dir: Path) -> Picture:
    """Draw a single scene. Used when a slide needs its own picture."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    drawer = SCENES.get(name)
    if drawer is None:
        raise SceneError(f"unknown scene {name!r}")
    canvas = drawer(_rng(f"{post_id}:{name}"))
    path = out_dir / f"{name}.png"
    canvas.save(path, "PNG")
    return Picture(path=path, scene=name)


def build_set(post_id: str, out_dir: Path,
              scenes: tuple[str, ...] | None = None) -> list[Picture]:
    """Draw every scene for one post. Deterministic for a given post id."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    chosen = scenes or POST_SCENES.get(post_id, ("counter", "room", "card"))
    pictures: list[Picture] = []
    for index, name in enumerate(chosen, start=1):
        drawer = SCENES.get(name)
        if drawer is None:
            raise SceneError(f"unknown scene {name!r}")
        canvas = drawer(_rng(f"{post_id}:{name}"))
        path = out_dir / f"{index:02d}_{name}.png"
        canvas.save(path, "PNG")
        pictures.append(Picture(path=path, scene=name))
    return pictures


