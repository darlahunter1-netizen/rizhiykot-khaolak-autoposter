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
import os
import re
import subprocess
import sys
import tempfile
import time
from typing import Sequence  # noqa: F401  (annotation only)
import uuid
from dataclasses import dataclass
from pathlib import Path

# The offline voice (Piper, local model) and the pitch shift that turns it into
# the cat. pitch < 1 lowers the voice; the length is preserved.
VOICE_NAME = "denis"
VOICE_PITCH = 0.82

VOICE = "ru-RU-DmitryNeural"      # edge-tts fallback only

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
# Two font defects, both found by looking at real frames rather than trusting
# the parameters:
#   1. Anton is Latin-only - 0 of 18 Russian letters - so every Cyrillic
#      subtitle was an empty box.
#   2. Google Fonts serves Montserrat only as a variable file whose default
#      weight is 100. MoviePy/Pillow does not set the axis, so "ExtraBold" drew
#      hairline letters that all but vanished on the video. The upstream
#      project publishes the static ExtraBold (weight 800) - use that.
FONT = "Montserrat-ExtraBold.ttf"
FONT_URL = ("https://raw.githubusercontent.com/JulietaUla/Montserrat/master/"
            "fonts/ttf/Montserrat-ExtraBold.ttf")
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


def _write_config(mpt_dir: Path, script: str = "") -> None:
    """Minimal MPT config. Written fresh each run so a stale file cannot leak in."""
    # Whisper listens to the voiceover to place each caption in time. What it
    # hears is not always what was said: on a real render "В Таиланде рыжий
    # кот" came back as "В Селанде реже и код". The prompt is the script
    # itself, which steers the decoding to the words that were actually
    # synthesised instead of to whatever sounded closest.
    # The prompt sits inside a TOML double-quoted string: any quote character
    # in the script would end it and break the whole config file.
    prompt = " ".join(script.split())[:900]
    for quote in ('"', "«", "»", "“", "”"):
        prompt = prompt.replace(quote, "'")
    config = f"""\
[app]
# Whisper is needed when the voiceover arrives as a file: there is no TTS
# timeline to build subtitles from, so the text is transcribed from the audio.
subtitle_provider = "whisper"
crlf = "\\n"
save_dir = ""
# MPT renders clips in parallel by default, and each worker holds a decoded
# 1080x1920 frame in memory. With six shots that peaked above the 2 GB a small
# runner has, and the job was OOM-killed mid-render. One worker is slower and
# finishes.
video_clip_concurrency = 1

[whisper]
# "base" with the script as prompt transcribes this narration word for word;
# "small" is more accurate but its 500 MB - 1 GB resident model is enough to
# push the renderer into swap and get the job killed.
model_size = "base"
device = "cpu"
compute_type = "int8"
initial_prompt = "{prompt}"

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
    """Duration and frame size, read from ffmpeg's own report.

    imageio-ffmpeg ships no ffprobe, so this parses `ffmpeg -i` on stderr:
    "Duration: 00:00:21.67" and "1080x1920". Parsing the wrong binary was
    silently returning (0.0, 0, 0) on perfectly good files.
    """
    try:
        import imageio_ffmpeg

        binary = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return 0.0, 0, 0
    result = subprocess.run(
        [binary, "-hide_banner", "-i", str(path)],
        capture_output=True, text=True, timeout=120, check=False,
    )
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


def ensure_font(mpt_dir: Path) -> Path:
    """Make sure MPT can see the subtitle font, installing it if needed.

    The workflow downloads the font, but the render is also run by hand and on
    fresh checkouts, and MPT refuses to start with a font name it cannot find
    under resource/fonts. The bundled copy in brand/ is the static ExtraBold
    (weight 800); this only copies it - no network involved.
    """
    target = Path(mpt_dir) / "resource" / "fonts" / FONT
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists() or target.stat().st_size < 100_000:
        source = Path(__file__).resolve().parent.parent / "brand" / FONT
        if not source.exists():
            raise RenderError(
                f"the subtitle font is missing at {source}; it ships with the "
                "repository and cannot be downloaded at render time"
            )
        target.write_bytes(source.read_bytes())
    return target


def _lean_env() -> dict:
    """Environment for MPT that keeps its memory peak low.

    OMP/MKL thread pools alone reserve a lot of address space; the render also
    spawns ffmpeg, so two of each is already more than a small runner can take.
    """
    env = dict(os.environ)
    env.update({
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1",
        "MALLOC_ARENA_MAX": "2",
    })
    return env


def _voice_available() -> bool:
    try:
        import piper  # noqa: F401
        return True
    except ImportError:
        return False


def render_reel(
    script: str,
    illustration: Path,
    terms: str,
    mpt_dir: Path,
    out_dir: Path,
    dry_run: bool = False,
    voice_name: str = VOICE_NAME,
    voice_pitch: float = VOICE_PITCH,
    illustrations: "Sequence[Path] | None" = None,
    clip_seconds: int = CLIP_DURATION,
    trim_to: float | None = None,
) -> Rendered | None:
    """One vertical Reel from an illustration plus a Russian script.

    The voice comes from Piper when it is installed: local model, no key, no
    rate limit. That is the normal path. edge-tts stays only as a fallback for
    machines without piper, and it is the reason the retry loop below exists.
    """
    mpt_dir = Path(mpt_dir)
    out_dir = Path(out_dir)
    if dry_run:
        # Nothing below this line is safe to run without a renderer, and a dry
        # run must not need one: it is the mode used before anything is armed.
        return None
    if not (mpt_dir / "cli.py").exists():
        raise RenderError(f"MoneyPrinterTurbo is not at {mpt_dir}")
    _write_config(mpt_dir, script)

    # One still for twenty seconds reads as a slideshow. Several crops of the
    # same drawing cut together look like camera set-ups instead, and each one
    # still gets MPT's Ken Burns zoom, so the frame is never frozen.
    ensure_font(mpt_dir)

    materials = list(illustrations) if illustrations else [Path(illustration)]
    for material in materials:
        if not Path(material).exists():
            raise RenderError(f"the illustration is missing: {material}")
    material_arg = ",".join(str(Path(m).resolve()) for m in materials)

    voiceover = None
    if _voice_available():
        from . import voice as voice_mod

        try:
            voiceover = voice_mod.build_voiceover(
                script, out_dir, voice=voice_name, pitch=voice_pitch
            )
        except voice_mod.VoiceError as exc:
            raise RenderError(f"the offline voiceover failed: {exc}") from exc

    out_dir.mkdir(parents=True, exist_ok=True)
    task_id = str(uuid.uuid4())
    command = [
        sys.executable, "cli.py",
        "--video-script", script,
        "--video-terms", terms or "cozy cafe interior, warm light",
        "--video-language", "ru-RU",
        "--video-aspect", "9:16",
        "--video-source", "local",
        "--video-materials", material_arg,
        "--video-concat-mode", "sequential",
        "--video-clip-duration", str(int(clip_seconds)),
        "--image-motion", "zoom",
        "--video-fit-mode", "cover",
    ]
    if voiceover is not None:
        # A real file skips TTS entirely; whisper supplies the caption timings.
        command += ["--custom-audio-file", str(voiceover.path)]
    else:
        command += ["--voice-name", VOICE, "--voice-rate", VOICE_RATE]
    command += [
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
        "--n-threads", "1",
        "--task-id", task_id,
    ]

    # edge-tts (Microsoft's free endpoint) answers an empty stream with
    # "No audio was received". It is a known, documented outage mode: it can
    # fail every voice from every machine for hours, then recover on its own.
    # Measured from this project: a whole evening of silence from the sandbox
    # AND from GitHub Actions, while the same text had worked an hour earlier.
    # Retries with backoff are the only thing that helps - and a run that ends
    # in NoAudioReceived must exit non-zero, so the scheduled slot is not
    # silently consumed by a Reel with no voice.
    # With a Piper file there is no TTS call to flake, so one attempt is enough.
    delays = (0, 20, 60) if voiceover is None else (0,)
    last_output = ""
    for delay in delays:
        if delay:
            time.sleep(delay)
        # MPT composites every caption frame in memory. On a 2 GB runner it got
        # OOM-killed at the final pass (exit -9, "Killed" in dmesg). One encoder
        # thread and one worker thread keep the peak inside that budget; the
        # extra minute of render time is cheaper than a dead job.
        result = subprocess.run(
            command, cwd=str(mpt_dir), capture_output=True, text=True,
            timeout=1800, check=False, env=_lean_env(),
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

    # Clips are whole seconds, so their total is never exactly the narration:
    # 7 shots at 4s is 28s of footage over 21s of voice, and MPT keeps the
    # combined length. The result played fine but sat on a still frame in
    # silence for the last three seconds. Cutting at the voice plus a short
    # tail is exact and costs one ffmpeg pass.
    if trim_to:
        trimmed = _trim(target, trim_to)
        if trimmed:
            target = trimmed

    # MPT leaves the source clips and the intermediate combines behind: a few
    # hundred megabytes per Reel. The daily job renders two posts and the
    # runner's disk is not large, so the task directory goes once the final
    # file is copied out. Nothing else reads it.
    task_dir = produced.parent
    try:
        import shutil
        shutil.rmtree(task_dir, ignore_errors=True)
    except Exception:
        pass
    return Rendered(
        path=target,
        duration=duration,
        width=width,
        height=height,
        size_bytes=target.stat().st_size,
    )


def _trim(path: Path, seconds: float) -> Path | None:
    """Cut a rendered Reel down to the narration length, re-encoding cleanly."""
    try:
        import imageio_ffmpeg

        binary = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None
    out = path.with_name(f"trimmed_{path.name}")
    result = subprocess.run(
        [binary, "-y", "-v", "error", "-i", str(path), "-t", f"{seconds:.2f}",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
         "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out)],
        capture_output=True, text=True, timeout=900, check=False,
    )
    if result.returncode != 0 or not out.exists() or out.stat().st_size < 100_000:
        out.unlink(missing_ok=True)
        return None
    path.unlink(missing_ok=True)
    final = path.with_name(path.name.replace("reel_", "reel_"))
    out.replace(final)
    return final


def command_preview(script: str, illustration: Path, terms: str,
                    illustrations: "Sequence[Path] | None" = None,
                    clip_seconds: int = CLIP_DURATION) -> list[str]:
    """The exact argv, for dry-run logs. No execution."""
    materials = list(illustrations) if illustrations else [Path(illustration)]
    return [
        "python", "cli.py",
        "--video-script", script[:60] + ("..." if len(script) > 60 else ""),
        "--video-terms", terms or "cozy cafe interior, warm light",
        "--video-language", "ru-RU",
        "--video-aspect", "9:16",
        "--video-source", "local",
        "--video-materials", ",".join(str(Path(m)) for m in materials),
        "--video-concat-mode", "sequential",
        "--video-clip-duration", str(int(clip_seconds)),
        "--voice-name", VOICE,
        "--voice-rate", VOICE_RATE,
        "--subtitle-position", f"{SUBTITLE_POSITION}:{CUSTOM_POSITION}",
        "--bgm-type", "none",
    ]
