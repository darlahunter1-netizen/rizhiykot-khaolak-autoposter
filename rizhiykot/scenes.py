"""Scene bank: selection, validation and bilingual copy assembly.

Content rules encoded here, not in a checklist someone has to remember:

  * nothing that claims stock, price, reviews, address or opening hours - the
    shop data is not confirmed yet, so those statements are rejected outright;
  * Russian and English are both mandatory for every publication;
  * a reel must fit the 15-35 second window at the configured voice rate;
  * every scene declares that its visual is an illustration, not a photograph.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

SCENES_PATH = Path(__file__).resolve().parent.parent / "content" / "scenes.json"

MIN_SECONDS = 15.0
MAX_SECONDS = 35.0
WORDS_PER_SECOND = 2.7            # measured for en-US neural voices at +15%
VOICE_RATE_PERCENT = 15

# Claims that require confirmed shop data. Until the user supplies it, these
# must never reach a caption.
UNCONFIRMED_CLAIMS = re.compile(
    r"("
    # English and Russian both: a rule that only catches one language is a hole.
    r"\b(price|prices|cost|costs|thb|baht|฿|usd|dollars?)\b"
    r"|\b(цен[аыуе]|ценам|стоимост[ьи]|стоит\s+\d|бат(ов|а)?|бахт)\b"
    r"|\b(in stock|available|sold out|в наличии|нет в наличии|в продаже|есть на складе)\b"
    r"|\b(review|reviews|отзыв|отзывы|распаковка|дегустац|unboxing|попробовали гости)\b"
    r"|\b(open|opens|opening hours|работаем|часы работы|адрес)\b"
    r"|\b(soi|beach road|near the|next to the|напротив|рядом с|в двух шагах|недалеко от)\b"
    r")",
    re.IGNORECASE,
)

# Anything that pretends to be documentary footage.
PHOTO_CLAIM = re.compile(
    r"\b(photo|photograph|real footage|снято|наше реальное фото|documentary)\b",
    re.IGNORECASE,
)

BANNED_STYLE = re.compile(r"(#\w+|https?://|\bemoji\b)")


class SceneError(RuntimeError):
    """A safe, printable scene error."""


@dataclass
class Scene:
    id: str
    kind: str
    topic: str
    hook_ru: str
    body_ru: str
    cta_ru: str
    hook_en: str
    body_en: str
    cta_en: str
    illustration: str
    terms: str = ""
    slides_ru: list[str] = None      # type: ignore[assignment]
    slides_en: list[str] = None      # type: ignore[assignment]

    def __post_init__(self) -> None:
        self.slides_ru = list(self.slides_ru or [])
        self.slides_en = list(self.slides_en or [])

    # ── copy ───────────────────────────────────────────────────────────────

    def voiceover(self) -> str:
        """What the cat says. Russian, as required for the character voice."""
        body = self.body_ru.rstrip(". ")
        sentences = [self.hook_ru.rstrip(". "), body, self.cta_ru.rstrip(". ")]
        return ". ".join(s for s in sentences if s) + "."

    def estimated_seconds(self) -> float:
        words = len(re.findall(r"\w+", self.voiceover()))
        rate = 1 + VOICE_RATE_PERCENT / 100
        return words / (WORDS_PER_SECOND * rate)

    def caption(self) -> str:
        """Bilingual caption. Russian first, then English, one blank line apart."""
        if self.kind == "carousel":
            ru_lines = [self.hook_ru, "", *[f"{i}. {s}" for i, s in enumerate(self.slides_ru, 1)],
                        "", self.cta_ru]
            en_lines = [self.hook_en, "", *[f"{i}. {s}" for i, s in enumerate(self.slides_en, 1)],
                        "", self.cta_en]
        else:
            ru_lines = [self.hook_ru, "", self.body_ru, "", self.cta_ru]
            en_lines = [self.hook_en, "", self.body_en, "", self.cta_en]
        caption = "\n".join(ru_lines).strip() + "\n\n———\n\n" + "\n".join(en_lines).strip()
        # The disclosure is not optional: every visual is generated.
        caption += "\n\nAI illustration · Иллюстрация, созданная ИИ"
        return caption


def load_scenes(path: Path | None = None) -> list[Scene]:
    raw = json.loads((path or SCENES_PATH).read_text(encoding="utf-8"))
    scenes = []
    for item in raw["scenes"]:
        scenes.append(
            Scene(
                id=item["id"],
                kind=item["kind"],
                topic=item["topic"],
                hook_ru=item["hook_ru"],
                body_ru=item["body_ru"],
                cta_ru=item["cta_ru"],
                hook_en=item["hook_en"],
                body_en=item["body_en"],
                cta_en=item["cta_en"],
                illustration=item["illustration"],
                terms=item.get("terms", ""),
                slides_ru=item.get("slides_ru"),
                slides_en=item.get("slides_en"),
            )
        )
    return scenes


def validate_scene(scene: Scene) -> tuple[bool, str]:
    for field_name in ("hook_ru", "body_ru", "cta_ru", "hook_en", "body_en", "cta_en"):
        value = getattr(scene, field_name)
        if not value or not value.strip():
            return False, f"{scene.id}: {field_name} is empty; both languages are required"

    text = " ".join([scene.hook_ru, scene.body_ru, scene.cta_ru,
                     scene.hook_en, scene.body_en, scene.cta_en,
                     *scene.slides_ru, *scene.slides_en])

    claim = UNCONFIRMED_CLAIMS.search(text)
    if claim:
        return False, (f"{scene.id}: contains an unconfirmed shop claim ({claim.group(0)!r}); "
                       "prices, stock, reviews, address and hours stay unpublished "
                       "until the user confirms them")

    if PHOTO_CLAIM.search(text):
        return False, f"{scene.id}: reads like a claim of real footage; visuals are illustrations"

    if BANNED_STYLE.search(text):
        return False, f"{scene.id}: hashtags, links and emoji are not allowed in captions"

    if scene.kind == "reel":
        seconds = scene.estimated_seconds()
        if seconds < MIN_SECONDS:
            return False, (f"{scene.id}: voiceover is ~{seconds:.1f}s, under the "
                           f"{MIN_SECONDS:.0f}s minimum")
        if seconds > MAX_SECONDS:
            return False, (f"{scene.id}: voiceover is ~{seconds:.1f}s, over the "
                           f"{MAX_SECONDS:.0f}s maximum")
    elif scene.kind == "carousel":
        # The bank lists the body slides only; the builder adds a cover and a
        # closing slide on top. Together they must land inside Instagram's
        # 5-7 window, which is what the renderer enforces - so a scene with 6
        # body slides passed this check and then failed at publish time with
        # 8 slides. Keeping the ranges in step here makes the failure happen
        # at validation, where it costs nothing.
        if not 3 <= len(scene.slides_ru) <= 5:
            return False, (f"{scene.id}: carousel needs 3-5 body slides (plus cover "
                           f"and closing slide), has {len(scene.slides_ru)}")
        if len(scene.slides_ru) != len(scene.slides_en):
            return False, f"{scene.id}: slides_ru and slides_en differ in length"
        for i, slide in enumerate(scene.slides_ru):
            if len(slide) > 120:
                return False, f"{scene.id}: slide {i + 1} is too long for the template"
    else:
        return False, f"{scene.id}: unknown kind {scene.kind!r}"

    return True, "ok"


def validate_all(scenes: list[Scene]) -> list[tuple[str, bool, str]]:
    return [(s.id, *validate_scene(s)) for s in scenes]


def choose_for_slot(
    scenes: list[Scene],
    kind: str,
    used_ids: set[str],
    day_index: int = 0,
) -> Scene:
    """Deterministic rotation: no randomness, no repeats until the pool cycles.

    Determinism matters more than variety here: the same day always yields the
    same scene, so a retried run cannot produce a different post for a slot
    that is already scheduled.
    """
    pool = [s for s in scenes if s.kind == kind]
    if not pool:
        raise SceneError(f"the scene bank has no scenes of kind {kind!r}")
    fresh = [s for s in pool if s.id not in used_ids]
    if not fresh:
        fresh = pool
        used_ids = set()  # pool cycled; start again
    index = day_index % len(fresh)
    return fresh[index]
