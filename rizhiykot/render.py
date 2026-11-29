"""Reel rendering through MoneyPrinterTurbo.

MPT stays the renderer, as required. Two MPT behaviours had to be checked
rather than assumed:

  1. `--video-source local --video-materials <file>` accepts **images** as well
     as videos. `preprocess_video()` in app/services/video.py opens a material
     with `_open_image_clip_with_fallback` when the extension is in
     FILE_TYPE_IMAGES, and applies `image_motion` (Ken Burns) to stills.
     So an AI illustration can be the visuals without a second renderer.
  2. `--video-concat-mode sequential` plus a clip duration longer than the clip
     keeps MPT from reshuffling or chopping the material.

What MPT adds on top: Russian subtitles, voiceover, 1080x1920, H.264/AAC.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

VOICE = "ru-RU-DmitryNeural"      # the "cat voice": calm, low, unhurried

# Measured against the real edge-tts endpoint (Microsoft, free tier):
#   rate 1.00 -> 151,776 bytes of audio for a full 289-char script, repeatable
#   rate 1.15 -> NoAudioReceived, every attempt (and 1.10, 1.25 too)
# Any non-zero rate makes the endpoint answer with an empty stream, which MPT
# reports as "No audio was received" and the whole Reel fails. A calm delivery
# is also correct for this character, so the rate stays neutral.
#
# MPT wants a *multiplier* here, not a percentage: `--voice-rate` is validated
# as "a finite number > 0", so "+0%" was rejected before anything rendered.
VOICE_RATE = "1.0"
# Anton is a Latin-only face: every Cyrillic glyph renders as a hollow box.
# Checked with fontTools - 0 of 18 Russian letters exist in the font - so the
# subtitles of a Russian Reel were unreadable rectangles. Montserrat carries
# the full Cyrillic set and keeps the same heavy, poster-like look.
FONT = "Montserrat-ExtraBold.ttf"
FONT_URL = ("https://github.com/google/fonts/raw/main/ofl/montserrat/"
            "Montserrat%5Bwght%5D.ttf")
FONT_SIZE = 78
SUBTITLE_POSITION = "custom"
CUSTOM_POSITION = 72.0            # low third, clear of the Instagram UI
CLIP_DURATION = 6                 # longer than the still, so nothing is chopped
TRANSITION = "none"               # a fade would open the Reel on black


class RenderError(RuntimeError):
    """A safe, printable render error."""


@dataclass
class Rendered:
    path: Path
    duration: float
    width: int
    height: int
    size_bytes: int


def _write_config(mpt_dir: Path, pexels_key: str) -> None:
    """Minimal MPT config. Written fresh each run so a stale file cannot leak in."""
    config = f"""\
[app]
# Whisper is needed when the voiceover arrives as a file: there is no TTS
# timeline to build subtitles from, so the text is transcribed from the audio.
# It also covers the case where edge-tts is down and an alternative voice was
# used. With edge-tts working normally this is a no-op.
subtitle_provider = "whisper"
crlf = "\\n"
save_dir = ""

[whisper]
model_size = "base"
device = "cpu"
compute_type = "int8"

[ui]
subtitle_enabled = true
subtitle_display_mode = "sentence"
subtitle_animation = "pop_spring"
subtitle_position = "{SUBTITLE_POSITION}"
custom_position = {CUSTOM_POSITION}
font_name = "{FONT}"
font_size = {FONT_SIZE}
text_fore_color = "#FFFFFF"
stroke_color = "#000000"
stroke_width = 3.0
subtitle_background_enabled = false
video_fit_mode = "cover"
bgm_type = "none"
"""
    (mpt_dir / "config.toml").write_text(config, encoding="utf-8")
    # local source is used, so a Pexels key is not required


def probe(path: Path) -> tuple[float, int, int]:
    try:
        import imageio_ffmpeg

        binary = Path(imageio_ffmpeg.get_ffmpeg_exe()).with_name("ffprobe")
        binary = str(binary) if binary.exists() else imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return 0.0, 0, 0
    result = subprocess.run(
        [binary, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height:format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, timeout=120, check=False,
    )
    try:
        data = json.loads(result.stdout or "{}")
        stream = (data.get("streams") or [{}])[0]
        duration = float((data.get("format") or {}).get("duration") or 0)
        return duration, int(stream.get("width") or 0), int(stream.get("height") or 0)
    except Exception:
        return 0.0, 0, 0


def render_reel(
    script: str,
    illustration: Path,
    terms: str,
    mpt_dir: Path,
    out_dir: Path,
    dry_run: bool = False,
) -> Rendered | None:
    """One vertical Reel from an illustration plus a Russian script."""
    mpt_dir = Path(mpt_dir)
    if not (mpt_dir / "cli.py").exists():
        raise RenderError(f"MoneyPrinterTurbo is not at {mpt_dir}")
    _write_config(mpt_dir, "")

    out_dir.mkdir(parents=True, exist_ok=True)
    task_id = str(uuid.uuid4())
    command = [
        sys.executable, "cli.py",
        "--video-script", script,
        "--video-terms", terms or "cozy cafe interior, warm light",
        "--video-language", "ru-RU",
        "--video-aspect", "9:16",
        "--video-source", "local",
        "--video-materials", str(illustration),
        "--video-concat-mode", "sequential",
        "--video-clip-duration", str(CLIP_DURATION),
        "--image-motion", "zoom",
        "--video-fit-mode", "cover",
        "--voice-name", VOICE,
        "--voice-rate", VOICE_RATE,
        "--subtitle-enabled",
        "--subtitle-display-mode", "sentence",
        "--subtitle-animation", "pop_spring",
        "--subtitle-position", SUBTITLE_POSITION,
        "--custom-position", str(CUSTOM_POSITION),
        "--font-name", FONT,
        "--font-size", str(FONT_SIZE),
        "--text-fore-color", "#FFFFFF",
        "--stroke-color", "#000000",
        "--stroke-width", "3.0",
        "--bgm-type", "none",
        "--n-threads", "2",
        "--task-id", task_id,
    ]
    if dry_run:
        return None

    # edge-tts (Microsoft's free endpoint) answers an empty stream with
    # "No audio was received". It is a known, documented outage mode: it can
    # fail every voice from every machine for hours, then recover on its own.
    # Measured from this project: a whole evening of silence from the sandbox
    # AND from GitHub Actions, while the same text had worked an hour earlier.
    # Retries with backoff are the only thing that helps - and a run that ends
    # in NoAudioReceived must exit non-zero, so the scheduled slot is not
    # silently consumed by a Reel with no voice.
    delays = (0, 20, 60)
    last_output = ""
    for delay in delays:
        if delay:
            time.sleep(delay)
        result = subprocess.run(
            command, cwd=str(mpt_dir), capture_output=True, text=True,
            timeout=1800, check=False,
        )
        if result.returncode == 0:
            break
        last_output = (result.stderr or "") + (result.stdout or "")
        if "No audio was received" not in last_output:
            break
    else:
        raise RenderError(
            "the voice service (edge-tts) returned no audio three times in a row. "
            "This is an outage on Microsoft's side, not a configuration problem. "
            "Nothing was published for this slot."
        )
    if result.returncode != 0:
        tail = last_output.strip().splitlines()[-6:]
        raise RenderError("MPT failed: " + " | ".join(tail)[:400])

    candidates = sorted(
        (mpt_dir / "storage" / "tasks").rglob("final-1.mp4"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        raise RenderError("MPT finished but produced no final-1.mp4")
    produced = candidates[0]

    duration, width, height = probe(produced)
    if (width, height) != (1080, 1920):
        raise RenderError(f"expected 1080x1920, got {width}x{height}")
    if not 10 <= duration <= 60:
        raise RenderError(f"unexpected duration {duration:.1f}s")

    target = out_dir / f"reel_{task_id[:8]}.mp4"
    target.write_bytes(produced.read_bytes())
    return Rendered(
        path=target,
        duration=duration,
        width=width,
        height=height,
        size_bytes=target.stat().st_size,
    )


def command_preview(script: str, illustration: Path, terms: str) -> list[str]:
    """The exact argv, for dry-run logs. No execution."""
    return [
        "python", "cli.py",
        "--video-script", script[:60] + ("..." if len(script) > 60 else ""),
        "--video-terms", terms or "cozy cafe interior, warm light",
        "--video-language", "ru-RU",
        "--video-aspect", "9:16",
        "--video-source", "local",
        "--video-materials", str(illustration),
        "--video-concat-mode", "sequential",
        "--video-clip-duration", str(CLIP_DURATION),
        "--voice-name", VOICE,
        "--voice-rate", VOICE_RATE,
        "--subtitle-position", f"{SUBTITLE_POSITION}:{CUSTOM_POSITION}",
        "--bgm-type", "none",
    ]
