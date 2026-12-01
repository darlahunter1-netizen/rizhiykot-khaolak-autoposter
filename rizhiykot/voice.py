"""Offline voiceover: Piper, no network, no key, no quota.

Why this exists. The voice is the one part of a Reel that used to depend on a
free third-party service. edge-tts (Microsoft's public endpoint) answers with an
empty stream often enough that a daily autopilot cannot rely on it: measured
here, a whole evening of silence from two different machines, then hours more
from GitHub Actions. A Reel without a voice is worse than no Reel.

Piper runs the neural model locally: 61 MB per voice, about two seconds for a
full script on one CPU core, no rate limits, identical output every time. The
model is fetched once and cached, and the GitHub workflow caches it between
runs.

The "cat" sound is not a separate voice - it is the same voice with the pitch
lowered and the pace slowed. ffmpeg does it in one filter chain:

    asetrate=<sr*0.82>,aresample=44100,atempo=1.2195

Lowering the sample rate drops the pitch; `atempo` undoes the slowdown that
came with it, so the result is a low, unhurried delivery at the original length.
"""
from __future__ import annotations

import subprocess
import urllib.request
import wave
from dataclasses import dataclass, field
from pathlib import Path

MODEL_REPO = "https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU"
CACHE_DIR = Path.home() / ".cache" / "rizhiykot" / "piper"

# Russian voices shipped by Piper. denis is the calmest; dmitri is flatter.
VOICES = {
    "denis": {"file": "ru_RU-denis-medium.onnx", "rate": 22050},
    "dmitri": {"file": "ru_RU-dmitri-medium.onnx", "rate": 22050},
    "ruslan": {"file": "ru_RU-ruslan-medium.onnx", "rate": 22050},
}

DEFAULT_VOICE = "denis"


class VoiceError(RuntimeError):
    """A safe, printable voice error."""


@dataclass
class Voiceover:
    path: Path
    voice: str
    duration: float
    pitch: float
    # One entry per spoken sentence: (start, end, text) in seconds, relative to
    # the first sample of the audio. Piper returns one audio chunk per sentence,
    # so these are measured, not estimated. This is what lets the subtitles
    # match the voice verbatim instead of being recovered from a transcript.
    sentences: list[tuple[float, float, str]] = field(default_factory=list)


def _ffmpeg() -> str:
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def _download(url: str, dest: Path, minimum: int = 1_000) -> None:
    """Fetch a file, refusing to keep a truncated one.

    A cut-off ONNX file fails deep inside onnxruntime with an obscure message,
    so the size is checked before it is moved into place. The JSON sidecar next
    to the model is only a few kilobytes, hence the per-call minimum.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": "rizhiykot-autopilot"})
    with urllib.request.urlopen(request, timeout=300) as response:
        tmp.write_bytes(response.read())
    if tmp.stat().st_size < minimum:
        size = tmp.stat().st_size
        tmp.unlink(missing_ok=True)
        raise VoiceError(f"downloaded file is too small ({size} bytes): {url}")
    tmp.replace(dest)


def ensure_model(voice: str = DEFAULT_VOICE, cache_dir: Path | None = None) -> Path:
    """Return a local .onnx path, downloading it once."""
    if voice not in VOICES:
        raise VoiceError(f"unknown voice {voice!r}; choose from {sorted(VOICES)}")
    cache = Path(cache_dir or CACHE_DIR)
    model = cache / VOICES[voice]["file"]
    config = model.with_suffix(".onnx.json")
    if not model.exists():
        _download(f"{MODEL_REPO}/{voice}/medium/{model.name}", model, minimum=10_000_000)
    if not config.exists():
        # The JSON carries the phoneme map; without it Piper cannot start.
        _download(f"{MODEL_REPO}/{voice}/medium/{config.name}", config)
    return model


def split_sentences(text: str) -> list[str]:
    """Sentence split that agrees with how Piper chunks the audio.

    Piper emits *one audio chunk per sentence*, and the chunk lengths are the
    only honest source of subtitle timings. The split therefore has to be the
    same split; if it were not, the nth subtitle would be timed against the
    nth audio chunk of a different sentence and the words would drift.
    """
    import re

    parts = [s.strip() for s in re.split(r"(?<=[.!?…])\s+", text.strip()) if s.strip()]
    if not parts:
        raise VoiceError("the script has no sentences to speak")
    return parts


def synthesize_timed(text: str, out_path: Path, voice: str = DEFAULT_VOICE,
                     length_scale: float = 1.12,
                     cache_dir: Path | None = None) -> list[tuple[float, float, str]]:
    """Text to WAV, returning the measured timing of every sentence.

    The audio is written in one pass; the timings come from the number of
    samples in each chunk, so they are exact to the sample rather than
    estimated from character counts.
    """
    try:
        from piper import PiperVoice, SynthesisConfig
    except ImportError as exc:  # pragma: no cover - install-time problem
        raise VoiceError("piper-tts is not installed; pip install piper-tts") from exc

    sentences = split_sentences(text)
    model = ensure_model(voice, cache_dir)
    try:
        engine = PiperVoice.load(str(model))
    except Exception as exc:
        raise VoiceError(f"cannot load the voice model {model.name}: {exc}") from exc

    out_path.parent.mkdir(parents=True, exist_ok=True)
    timings: list[tuple[float, float, str]] = []
    cursor = 0.0
    try:
        import numpy as np

        with wave.open(str(out_path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            first = True
            index = 0
            for chunk in engine.synthesize(text,
                                           SynthesisConfig(length_scale=length_scale)):
                samples = np.asarray(chunk.audio_float_array, dtype="float32")
                seconds = len(samples) / float(chunk.sample_rate)
                if first:
                    handle.setframerate(chunk.sample_rate)
                    first = False
                handle.writeframes((np.clip(samples, -1.0, 1.0) * 32767)
                                   .astype("<i2").tobytes())
                label = sentences[index] if index < len(sentences) else ""
                timings.append((cursor, cursor + seconds, label))
                cursor += seconds
                index += 1
    except VoiceError:
        raise
    except Exception as exc:
        raise VoiceError(f"piper could not synthesise the script: {exc}") from exc
    if not out_path.exists() or out_path.stat().st_size < 5_000:
        raise VoiceError("piper produced an empty voiceover")
    if len(timings) != len(sentences):
        # Not fatal, but the caller must not pretend the subtitles are exact.
        # Re-spread the available chunks over the real audio length instead.
        total = cursor or 1.0
        step = total / len(sentences)
        timings = [(i * step, (i + 1) * step, part)
                   for i, part in enumerate(sentences)]
    return timings


def apply_cat_character(wav: Path, mp3: Path, pitch: float = 0.82) -> Path:
    """Lower the pitch and keep the length. pitch=1.0 means untouched."""
    binary = _ffmpeg()
    mp3.parent.mkdir(parents=True, exist_ok=True)
    if abs(pitch - 1.0) < 0.01:
        args = [binary, "-y", "-v", "error", "-i", str(wav),
                "-ar", "44100", "-ac", "1", "-b:a", "128k", str(mp3)]
    else:
        args = [
            binary, "-y", "-v", "error", "-i", str(wav),
            "-af", f"asetrate=22050*{pitch:.4f},aresample=44100,atempo={1 / pitch:.4f}",
            "-ar", "44100", "-ac", "1", "-b:a", "128k", str(mp3),
        ]
    result = subprocess.run(args, capture_output=True, text=True, timeout=300)
    if result.returncode != 0 or not mp3.exists():
        raise VoiceError("ffmpeg could not apply the voice character")
    return mp3


def build_voiceover(text: str, out_dir: Path, voice: str = DEFAULT_VOICE,
                    pitch: float = 0.82, length_scale: float = 1.12,
                    cache_dir: Path | None = None) -> Voiceover:
    """One call: model -> speech -> cat character -> mp3, with timings.

    The pitch shift is a sample-rate change followed by an `atempo` correction,
    which leaves the duration untouched, so the timings measured on the WAV are
    still valid on the MP3.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    wav = out_dir / f"voice_{voice}.wav"
    mp3 = out_dir / f"voice_{voice}.mp3"
    timings = synthesize_timed(text, wav, voice=voice, length_scale=length_scale,
                               cache_dir=cache_dir)
    apply_cat_character(wav, mp3, pitch=pitch)
    wav.unlink(missing_ok=True)
    return Voiceover(path=mp3, voice=voice, duration=_duration(mp3), pitch=pitch,
                     sentences=timings)


def _duration(path: Path) -> float:
    import re

    result = subprocess.run([_ffmpeg(), "-i", str(path)],
                            capture_output=True, text=True, timeout=120)
    match = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", result.stderr or "")
    if not match:
        return 0.0
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def available() -> bool:
    """True when the offline engine can actually run here.

    The check imports Piper rather than looking for a binary: piper-tts is a
    Python package with a native model, and an import failure is the same
    signal the synthesiser itself would hit a moment later.
    """
    try:
        import piper  # noqa: F401
    except ImportError:
        return False
    return True
