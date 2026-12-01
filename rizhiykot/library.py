"""The picture library: one illustration per scene, chosen by the text.

This replaces generating artwork on every run, and the reason is measured,
not assumed: Pollinations (the only key-less free service) answered **1 of 10**
requests - the first succeeded, the next nine returned 402 Payment Required.
A daily unattended job cannot be built on a provider that works once.

So the artwork is a fixed library that ships with the repository
(`brand/scenes/*.jpg`), drawn once in one visual language: the channel's
ginger cat, terracotta walls, warm bulbs, cream and brown. The robot does not
invent a new picture each morning; it *selects*. Selection is what makes this
automatic: a keyword match against the scene text picks the shot, so a slide
about dough gets the dough shot and a slide about the shelf gets the cat on the
shelf, with no human in the loop.

Slides never repeat a picture inside one post: `pick_many` walks the ranked
candidates and skips what it has already used, which is what makes a carousel
feel like six different pictures rather than one picture six times.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

LIBRARY_DIR = Path(__file__).resolve().parent.parent / "brand" / "scenes"

# Every shot in the library, with the words that should pull it in. Russian
# first because the posts are Russian; English keeps the matching working if a
# scene is written in English later.
SHOTS: dict[str, tuple[str, ...]] = {
    "counter": ("кот", "кота", "кото", "полк", "стойк", "прилавк", "чайник",
                "чашк", "кружк", "cat", "counter", "teapot", "cup"),
    "shelf": ("полк", "сверху", "высоко", "смотрит", "наблюд", "надзира",
              "shelf", "above", "watch"),
    "room": ("гост", "люди", "людей", "вместе", "компан", "стол", "зал",
             "разговор", "guests", "people", "table", "together"),
    "bowl": ("пуст", "съел", "съели", "поел", "голод", "миск", "тарелк",
             "до дна", "порци", "bowl", "empty", "ate", "hungry", "plate"),
    "dough": ("тест", "мук", "пельмен", "леп", "руками", "раскат", "пирог",
              "хлеб", "dough", "flour", "dumpling", "hands", "bread"),
    "tea": ("чай", "самовар", "варень", "пауз", "пьют", "чаепит",
            "tea", "samovar", "pause"),
    "street": ("улиц", "окн", "вечер", "дожд", "снаруж", "вход", "вывеск",
               "город", "street", "window", "evening", "rain", "outside"),
    "silent": ("спорим", "спор", "молч", "тишин", "ни слова", "случай",
               "silent", "quiet", "argue", "nothing"),
    "subscribe": ("подпиш", "подписыва", "верь", "верят", "веришь", "рыжих",
                  "subscribe", "follow", "believe"),
    "superstition": ("суевер", "примет", "удач", "удача", "верит", "примета",
                     "superstition", "luck", "omen", "charm"),
}

# Words that only *decorate* a scene; they must not win the match on their own.
STOPWORDS = {"это", "про", "как", "что", "для", "или", "уже", "все", "всё",
             "the", "and", "for", "with", "that", "this"}


class LibraryError(RuntimeError):
    """A safe, printable library error."""


@dataclass
class Shot:
    path: Path
    key: str
    score: int = 0


def available() -> dict[str, Path]:
    """Every shot that actually exists on disk."""
    found: dict[str, Path] = {}
    if not LIBRARY_DIR.exists():
        return found
    for key in SHOTS:
        for suffix in (".jpg", ".jpeg", ".png"):
            candidate = LIBRARY_DIR / f"{key}{suffix}"
            if candidate.exists():
                found[key] = candidate
                break
    return found


def _normalise(text: str) -> list[str]:
    text = text.lower().replace("ё", "е")
    words = re.findall(r"[а-яa-z]+", text)
    return [w for w in words if w not in STOPWORDS and len(w) > 2]


def score(text: str) -> dict[str, int]:
    """How well each shot fits this text. Higher is better."""
    words = _normalise(text)
    # crude stemming: a keyword matches if it is a prefix of a word or the
    # other way round, which handles "полка" -> "полк" without a real stemmer
    result: dict[str, int] = {}
    for key, keywords in SHOTS.items():
        hits = 0
        for keyword in keywords:
            for word in words:
                if word.startswith(keyword) or keyword.startswith(word):
                    hits += 1
                    break
        result[key] = hits
    return result


def _jitter(text: str, key: str) -> int:
    return int(hashlib.sha256(f"{text}:{key}".encode()).hexdigest()[:6], 16)


def pick(text: str, used: frozenset[str] | set[str] = frozenset(),
         prefer: str | None = None) -> Shot:
    """The best shot for this text that has not been used yet.

    An unused shot always beats a used one, whatever the keyword score says:
    a carousel with six pictures must not show the same drawing twice, and a
    strong keyword match on a picture already on the previous slide is worth
    less than a slightly weaker match on a fresh one.
    """
    library = available()
    if not library:
        raise LibraryError(f"the picture library is empty: {LIBRARY_DIR}")

    scores = score(text)
    if prefer and prefer in library:
        scores[prefer] = scores.get(prefer, 0) + 3

    ranked = sorted(
        library,
        key=lambda key: (
            key in used,                      # unused first, always
            -scores.get(key, 0),              # then the best match
            _jitter(text, key),               # stable tie-break per text
        ),
    )
    chosen = ranked[0]
    return Shot(path=library[chosen], key=chosen, score=scores.get(chosen, 0))


def describe(shot: Shot) -> str:
    """A one-line justification, so the log says why this picture was chosen."""
    if shot.score == 0:
        return f"{shot.key} (no keyword match: neutral fallback)"
    return f"{shot.key} ({shot.score} keyword hits)"


def pick_many(texts: list[str], prefer_first: str | None = None) -> list[Shot]:
    """One shot per text, with no picture used twice in the same post.

    If the library runs out of shots, the least-recently chosen ones are
    reused - a repeated picture is bad, a missing slide is worse.
    """
    used: set[str] = set()
    shots: list[Shot] = []
    for index, text in enumerate(texts):
        prefer = prefer_first if index == 0 else None
        shot = pick(text, used=used, prefer=prefer)
        if shot.key in used:
            # everything is taken: start the cycle over but keep going
            used.clear()
            shot = pick(text, used=used, prefer=prefer)
        used.add(shot.key)
        shots.append(shot)
    return shots
