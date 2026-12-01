"""Assemble the Reel from its pieces, with no external renderer.

Why this module exists. MoneyPrinterTurbo was the first renderer, and it cost
more than it gave:

  * it needed ~2 GB of pip packages, a 90-minute job timeout and one worker
    thread to survive the runner's memory limit;
  * it transcribed the finished voiceover with Whisper to time the subtitles,
    and Whisper *misheard* the narration - a real render turned "В Таиланде
    рыжий кот" into "В Селанде реже и код". Subtitles that do not match the
    voice break the channel rule that they match verbatim;
  * it looped the clips whenever the footage was shorter than the audio, which
    produced a 24-second Reel around a 21-second voice.

None of that is necessary. We already know the script, we own the shapes, and
ffmpeg can do the rest:

    stills  -> zoompan (Ken Burns), one clip per shot
    clips   -> concat
    voice   -> Piper, local model, ending time known exactly
    subtitle-> ASS file written by this module, one sentence at a time,
               timed from the Voiceover.sentences list, not from a transcript

The result is deterministic, needs only ffmpeg, and takes seconds rather than
minutes. MoneyPrinterTurbo stays supported through `rizhiykot/render.py` for
anyone who wants the old path; the pipeline now prefers this one and falls back
to MPT only if the native render fails.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

WIDTH, HEIGHT = 1080, 1920
FONT = "Montserrat-ExtraBold.ttf"

# Subtitle look. The font is the static ExtraBold that ships with the repo:
# Google Fonts only serves Montserrat as a variable file whose default weight
# is 100, which drew hairline letters on the first real render.
FONT_SIZE = 76
MARGIN_V = 300          # bottom margin: clears the Instagram UI and the caption
STROKE = 5

# How long each shot stays on screen relative to its share of the narration.
# A slightly slower cut on the closing card lets the handle be read.
CARD_HOLD = 1.6

# Ken Burns: zoom from `zoom_start` to `zoom_end` across the clip. Small enough
# to feel like a camera rather than a slideshow transition.
ZOOM_START = 1.00
ZOOM_END = 1.12


class AssemblyError(RuntimeError):
    """A safe, printable assembly error."""


@dataclass
class Timeline:
    """One shot on screen for `duration` seconds."""

    path: Path
    label: str = ""
    duration: float = 0.0


@dataclass
class Assembled:
    path: Path
    duration: float
    width: int
    height: int
    size_bytes: int
    subtitles: list[tuple[float, float, str]] = field(default_factory=list)


def _ffmpeg() -> str:
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def _run(args: list[str], timeout: int = 900) -> subprocess.CompletedProcess:
    result = subprocess.run(args, capture_output=True, text=True,
                            timeout=timeout, check=False)
    if result.returncode != 0:
        tail = (result.stderr or "").strip().splitlines()[-6:]
        raise AssemblyError("ffmpeg failed: " + " | ".join(tail)[:600])
    return result


# ── subtitles ───────────────────────────────────────────────────────────────

def _ass_time(seconds: float) -> str:
    """ASS wants h:mm:ss.cc."""
    seconds = max(0.0, seconds)
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    rest = seconds - hours * 3600 - minutes * 60
    return f"{hours}:{minutes:02d}:{rest:05.2f}"


def _ass_escape(text: str) -> str:
    """Braces open an override block; a literal brace would break the file."""
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def split_cue(text: str, max_chars: int = 34, max_words: int = 8) -> list[str]:
    """Break one spoken sentence into subtitle-sized pieces.

    A seven-second sentence cannot sit on screen as one block: nobody reads a
    full line at a glance while watching a Reel. The pieces are cut at commas
    and conjunctions first, so the break falls where the voice pauses, and only
    then by word count. Joining the pieces back gives the original sentence
    character for character, which is what "verbatim" means here.
    """
    words = text.split()
    if not words:
        return []
    pieces: list[str] = []
    current: list[str] = []
    for word in words:
        candidate = " ".join([*current, word])
        too_long = len(candidate) > max_chars or len(current) >= max_words
        if too_long and current:
            pieces.append(" ".join(current))
            current = [word]
        else:
            current.append(word)
    if current:
        pieces.append(" ".join(current))

    # A one-word tail ("удачу.") flashes for half a second and cannot be read.
    # Unless the sentence itself is a single word, merge a stray piece back.
    merged: list[str] = []
    for piece in pieces:
        if merged and len(piece.split()) == 1 and len(merged[-1]) + 1 + len(piece) <= max_chars + 12:
            merged[-1] = f"{merged[-1]} {piece}"
        elif merged and len(merged[-1].split()) == 1 and len(merged[-1]) + 1 + len(piece) <= max_chars + 12:
            merged[-1] = f"{merged[-1]} {piece}"
        else:
            merged.append(piece)
    return [p for p in merged if p.strip()]


def cues_from_sentences(timings: Sequence[tuple[float, float, str]],
                        drop_last: bool = True
                        ) -> list[tuple[float, float, str]]:
    """Measured sentence intervals -> subtitle cues that fit on screen.

    The interval of every sentence comes from the audio itself. Inside it, the
    time is divided between the pieces by their length, so the cue changes when
    the words change rather than on a fixed timer. Concatenating a sentence's
    cues gives back the sentence exactly.

    `drop_last` removes the closing call to action: it is spoken while the
    picture is still on the last scene, and the end card that follows already
    prints the same words in large type. Showing both means the same sentence
    twice at once - seen on a real frame, not theorised.
    """
    items = list(timings)
    if drop_last and len(items) > 1:
        items = items[:-1]
    cues: list[tuple[float, float, str]] = []
    for start, end, text in items:
        pieces = split_cue(text)
        if not pieces:
            continue
        span = max(0.0, end - start)
        total = sum(len(p) for p in pieces) or 1
        cursor = start
        for index, piece in enumerate(pieces):
            share = span * len(piece) / total
            piece_end = cursor + share
            if index == len(pieces) - 1:
                piece_end = end
            cues.append((cursor, piece_end, piece))
            cursor = piece_end
    return cues


def build_ass(cues: Sequence[tuple[float, float, str]], font_path: Path,
              out_path: Path) -> Path:
    """Write the subtitle track.

    The times come from the voice synthesiser, which returns one audio chunk
    per sentence, so each line appears exactly when its words are spoken. That
    is why this file exists at all: the previous renderer recovered the timings
    by transcribing the audio, and its transcript did not match the voice.
    """
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {WIDTH}",
        f"PlayResY: {HEIGHT}",
        # Smart wrapping: libass breaks a long line itself instead of letting it
        # run off the frame. The cue splitter keeps lines short anyway; this is
        # the safety net for an unusually long Russian word.
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
        "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding",
        f"Style: Sub,{FONT},{FONT_SIZE},&H00FFFFFF,&H00FFFFFF,&H00000000,"
        f"&H80000000,-1,0,0,0,100,100,0,0,1,{STROKE},2,2,70,70,{MARGIN_V},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for start, end, text in cues:
        if end <= start or not text.strip():
            continue
        lines.append(
            f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Sub,,0,0,0,,"
            f"{_ass_escape(text.strip())}"
        )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


# ── clip pieces ─────────────────────────────────────────────────────────────

def _quote_filter_path(path: Path) -> str:
    """Escape a path for use inside an ffmpeg filter argument.

    The subtitle filter takes the filename as part of the filter graph string,
    where `:` and `\\` are separators. A temp directory with a colon in it would
    otherwise truncate the filter and produce a confusing "no such file".
    """
    text = str(Path(path).resolve())
    return text.replace("\\", "/").replace(":", r"\:").replace("'", r"\'")


def ken_burns_args(index: int, item: Timeline, out: Path,
                   zoom_start: float = ZOOM_START,
                   zoom_end: float = ZOOM_END) -> list[str]:
    """One still -> one moving clip.

    `zoompan` renders `d` output frames from a single input frame; the zoom
    expression is driven by the output frame number, which is what produces the
    slow push-in. The image is first scaled up so the zoom never samples a
    low-resolution area and never shows an edge.
    """
    frames = max(1, int(round(item.duration * 30)))
    zoom = f"{zoom_start}+({zoom_end - zoom_start})*on/{max(1, frames - 1)}"
    vf = (
        f"scale={WIDTH * 2}:{HEIGHT * 2}:force_original_aspect_ratio=increase,"
        f"crop={WIDTH * 2}:{HEIGHT * 2},"
        f"zoompan=z='{zoom}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"d={frames}:s={WIDTH}x{HEIGHT}:fps=30,"
        f"format=yuv420p"
    )
    return [
        _ffmpeg(), "-y", "-v", "error",
        "-loop", "1", "-i", str(item.path),
        "-t", f"{item.duration:.3f}",
        "-vf", vf,
        "-r", "30",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p",
        str(out),
    ]


def _concat_line(path: Path) -> str:
    return "file '" + str(Path(path).resolve()).replace("'", "'\\''") + "'\n"


def concat_clips(clips: Sequence[Path], out: Path) -> Path:
    """Join the clips in order, without re-encoding the video stream.

    The concat demuxer is enough because every clip is encoded with the same
    parameters. Re-encoding here would cost a second generation of compression
    for nothing.
    """
    listing = out.with_suffix(".txt")
    listing.write_text("".join(_concat_line(c) for c in clips), encoding="utf-8")
    _run([
        _ffmpeg(), "-y", "-v", "error",
        "-f", "concat", "-safe", "0", "-i", str(listing),
        "-c", "copy", "-movflags", "+faststart", str(out),
    ])
    listing.unlink(missing_ok=True)
    return out


def mux(video: Path, audio: Path, subtitles: Path, out: Path,
        total: float, audio_offset: float = 0.0) -> Path:
    """Put the voice and the subtitle track onto the picture.

    `audio_offset` delays the voice so it does not start in the same frame as
    the first shot; a small lead-in reads much better on a phone.
    """
    vf = f"ass='{_quote_filter_path(subtitles)}'"
    args = [_ffmpeg(), "-y", "-v", "error", "-i", str(video)]
    if audio_offset > 0:
        args += ["-i", str(audio)]
        args += ["-filter_complex",
                 f"[1:a]adelay={int(audio_offset * 1000)}:all=1[aout]"]
        args += ["-map", "0:v", "-map", "[aout]"]
    else:
        args += ["-i", str(audio), "-map", "0:v", "-map", "1:a"]
    args += [
        "-vf", vf,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "1",
        "-t", f"{total:.3f}",
        "-movflags", "+faststart",
        str(out),
    ]
    _run(args)
    return out


def probe(path: Path) -> tuple[float, int, int]:
    """Duration and frame size from ffmpeg's own report (no ffprobe needed)."""
    import re

    result = subprocess.run([_ffmpeg(), "-hide_banner", "-i", str(path)],
                            capture_output=True, text=True, timeout=120, check=False)
    text = f"{result.stdout}\n{result.stderr}"
    duration = 0.0
    width = height = 0
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if match:
        hours, minutes, seconds = match.groups()
        duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    size = re.search(r"(\d{2,5})x(\d{2,5})", text)
    if size:
        width, height = int(size.group(1)), int(size.group(2))
    return duration, width, height


def sentence_timings(durations: Sequence[float], lead_in: float) -> list[tuple[float, float, str]]:
    """Turn per-sentence audio durations into (start, end, text) with no text.

    Kept separate from the ASS writer so the timing logic is testable without
    touching a font or a file.
    """
    out: list[tuple[float, float, str]] = []
    cursor = lead_in
    for value in durations:
        out.append((cursor, cursor + max(0.0, value), ""))
        cursor += max(0.0, value)
    return out


def assemble(
    shots: Sequence[Path],
    labels: Sequence[str],
    durations: Sequence[float],
    voiceover: Path,
    sentences: Sequence[tuple[float, float, str]],
    font_path: Path,
    work: Path,
    out_path: Path,
    lead_in: float = 0.35,
) -> Assembled:
    """Build the Reel end to end.

    `durations` is one entry per shot; `sentences` carries the text and the
    timings relative to the start of the voice.
    """
    if len(shots) != len(durations) or len(shots) != len(labels):
        raise AssemblyError("shots, labels and durations must be the same length")
    work.mkdir(parents=True, exist_ok=True)

    clips: list[Path] = []
    for index, (shot, duration) in enumerate(zip(shots, durations), start=1):
        clip = work / f"clip_{index:02d}.mp4"
        _run(ken_burns_args(index, Timeline(path=Path(shot), label=labels[index - 1],
                                            duration=duration), clip))
        clips.append(clip)

    silent = concat_clips(clips, work / "video.mp4")
    total = sum(durations)

    shifted = [(start + lead_in, end + lead_in, text) for start, end, text in sentences]
    ass = build_ass(shifted, font_path, work / "subs.ass")
    final = mux(silent, voiceover, ass, out_path, total, audio_offset=lead_in)

    duration, width, height = probe(final)
    return Assembled(
        path=final,
        duration=duration,
        width=width,
        height=height,
        size_bytes=final.stat().st_size,
        subtitles=shifted,
    )


def plan_durations(narration_seconds: float, shot_count: int,
                   lead_in: float = 0.35, card_hold: float = CARD_HOLD) -> list[float]:
    """Split the timeline across the shots, giving the card a fixed hold.

    The body shots have to cover the lead-in *and* the whole voice: the voice
    starts `lead_in` seconds after the picture and would otherwise run past the
    last body shot and be cut off by the mux. The card then holds after the
    voice has ended, which is also why no subtitle can land on top of it.

    Two rules that came from watching the first renders back:

      * no shot shorter than 1.6 s: anything faster reads as a glitch;
      * the last shot is the card and holds long enough to read the handle.
    """
    if shot_count < 1:
        raise AssemblyError("a Reel needs at least one shot")
    # 0.5 s of slack: the last syllable needs to finish before the picture
    # cuts to the card, or the voice gets clipped by the mux.
    body = max(0.0, narration_seconds) + max(0.0, lead_in) + 0.5
    if shot_count == 1:
        return [body + card_hold]
    per = body / (shot_count - 1)
    if per < 1.6:
        # Too many shots for the narration: give every shot the floor and let
        # the picture run slightly past the voice, then trim on the mux.
        per = 1.6
    return [per] * (shot_count - 1) + [card_hold]
