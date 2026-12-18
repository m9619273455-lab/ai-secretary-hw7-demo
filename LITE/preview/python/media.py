import json
import math
import subprocess
import wave
from pathlib import Path
from time import monotonic

from settings import MAX_DURATION

VENDOR = Path(__file__).resolve().parent / "vendor"


class MediaError(Exception):
    """A permanent rejection with a reportable code and no program output."""


def elapsed_ms(start):
    return round((monotonic() - start) * 1000)


def extract_audio(source: Path, audio: Path, media_type: str, ffmpeg: Path, ffprobe: Path):
    start = monotonic()
    try:
        probe = subprocess.run([
            str(ffprobe), "-v", "error", "-protocol_whitelist", "file",
            "-format_whitelist", "mov,matroska,webm",
            "-show_entries", "format=format_name,duration:format_tags=major_brand:stream=codec_type,codec_name",
            "-of", "json", str(source),
        ], capture_output=True, check=True, timeout=20)
        info = json.loads(probe.stdout)
    except (subprocess.CalledProcessError, ValueError):
        raise MediaError("unsupported_media") from None
    probe_ms = elapsed_ms(start)
    format_info = info.get("format", {})
    formats = format_info.get("format_name", "").split(",")
    streams = info.get("streams", [])
    videos = [entry for entry in streams if entry.get("codec_type") == "video"]
    audio_streams = [entry for entry in streams if entry.get("codec_type") == "audio"]
    if not videos:
        raise MediaError("no_video")
    if media_type == "video/webm":
        with source.open("rb") as stream:
            header = stream.read(4096)
        if "webm" not in formats or b"\x42\x82\x84webm" not in header:
            raise MediaError("unsupported_container")
    elif media_type != "video/mp4" or "mp4" not in formats or not format_info.get("tags", {}).get("major_brand"):
        raise MediaError("unsupported_container")
    if not audio_streams:
        raise MediaError("no_audio")
    try:
        duration = float(format_info.get("duration", "nan"))
    except (TypeError, ValueError):
        raise MediaError("invalid_duration") from None
    if not math.isfinite(duration) or not 0 < duration <= MAX_DURATION:
        raise MediaError("invalid_duration")
    start = monotonic()
    try:
        subprocess.run([
            str(ffmpeg), "-nostdin", "-v", "error", "-xerror", "-threads", "1", "-protocol_whitelist", "file",
            "-format_whitelist", "mov,matroska,webm", "-i", str(source), "-map", "0:a:0", "-vn",
            "-t", str(MAX_DURATION), "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(audio),
        ], capture_output=True, check=True, timeout=85)
    except subprocess.CalledProcessError:
        raise MediaError("audio_extraction_failed") from None
    extract_ms = elapsed_ms(start)
    return {
        "container": "webm" if media_type == "video/webm" else "mp4",
        "video_codec": videos[0]["codec_name"], "audio_codec": audio_streams[0]["codec_name"],
        "duration_seconds": round(duration, 3), "probe_ms": probe_ms, "extract_ms": extract_ms,
        "audio_bytes": audio.stat().st_size, "workspace_bytes": source.stat().st_size + audio.stat().st_size,
    }


def mock_transcribe(audio: Path) -> str:
    try:
        with wave.open(str(audio), "rb") as wav:
            if wav.getframerate() != 16000 or wav.getnchannels() != 1 or not wav.readframes(1):
                raise MediaError("invalid_extracted_audio")
    except (wave.Error, EOFError, OSError):
        raise MediaError("invalid_extracted_audio") from None
    return "MOCK: синтетическая звуковая дорожка извлечена и прочитана."


def mock_summarize(transcript: str) -> dict:
    return {"mode": "MOCK", "summary": transcript, "decisions": [], "tasks": [], "open_questions": []}
