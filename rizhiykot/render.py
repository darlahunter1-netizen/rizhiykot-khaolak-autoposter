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
import uuid
from dataclasses import dataclass
from pathlib import Path

VOICE = "ru-RU-DmitryNeural"      # the "cat voice": calm, low, unhurried
VOICE_RATE = "1.15"
FONT = "Anton-Regular.ttf"
FONT_SIZE = 84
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

    result = subprocess.run(
        command, cwd=str(mpt_dir), capture_output=True, text=True, timeout=1800, check=False
    )
    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip().splitlines()[-6:]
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
