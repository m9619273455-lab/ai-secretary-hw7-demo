from __future__ import annotations

import json
import math
import subprocess
import tempfile
import uuid
from pathlib import Path

from fastapi import HTTPException, UploadFile, status

from .config import Settings

ALLOWED_AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a"}
_AUDIO_MIME_TYPES = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
}


def safe_audio_name(name: str | None) -> str:
    cleaned = Path(name or "audio").name
    # Keep only a display-safe basename; the generated storage name is unrelated.
    import re

    return re.sub(r"[^\w.() -]", "_", cleaned, flags=re.UNICODE)[:255]


def audio_duration_seconds(path: Path, ffprobe: str = "ffprobe", *, strict_limit: int | None = None) -> int:
    limits = ["-protocol_whitelist", "file", "-format_whitelist", "wav,mp3,mov"] if strict_limit else []
    try:
        completed = subprocess.run(
            [ffprobe, "-v", "error", *limits, "-show_entries", "format=duration", "-of", "json", str(path)],
            check=True,
            capture_output=True,
            text=True,
            timeout=20,
        )
        duration = json.loads(completed.stdout).get("format", {}).get("duration")
        value = float(duration)
        if not math.isfinite(value) or value <= 0:
            raise ValueError
        if strict_limit and value > strict_limit:
            raise HTTPException(413, "В демонстрации аудио должно быть не длиннее пяти минут")
        return max(1, round(value))
    except (OSError, ValueError, TypeError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Не удалось определить длительность аудиозаписи") from exc


def _signature_ok(extension: str, data: bytes) -> bool:
    if extension == ".wav":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"
    if extension == ".m4a":
        return len(data) >= 12 and data[4:8] == b"ftyp"
    if extension == ".mp3":
        return data.startswith(b"ID3") or (len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0)
    return False


async def save_audio(upload: UploadFile, settings: Settings) -> tuple[str, str, int]:
    original_name = safe_audio_name(upload.filename)
    extension = Path(original_name).suffix.lower()
    if extension not in ALLOWED_AUDIO_EXTENSIONS:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Поддерживаются только MP3, WAV и M4A")
    data = await upload.read(settings.max_audio_bytes + 1)
    if len(data) > settings.max_audio_bytes:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Аудиофайл превышает лимит 100 МБ")
    if not data:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Аудиофайл пуст")
    if not _signature_ok(extension, data):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Аудиофайл повреждён или имеет неверный формат")
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex}{extension}"
    path = settings.storage_dir / stored_name
    path.write_bytes(data)
    try:
        duration = (audio_duration_seconds(path, settings.ffprobe_command, strict_limit=settings.max_audio_duration_seconds)
                    if settings.public_demo else audio_duration_seconds(path, settings.ffprobe_command))
        if settings.public_demo:
            target = path.with_name(f"{path.stem}-pcm.wav")
            try:
                subprocess.run(
                    [settings.ffmpeg_command, "-nostdin", "-v", "error", "-xerror", "-threads", "1",
                     "-protocol_whitelist", "file", "-format_whitelist", "wav,mp3,mov", "-i", str(path),
                     "-map", "0:a:0", "-vn", "-t", str(settings.max_audio_duration_seconds + 1),
                     "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(target)],
                    check=True, capture_output=True, timeout=65,
                )
                duration = audio_duration_seconds(target, settings.ffprobe_command,
                                                  strict_limit=settings.max_audio_duration_seconds)
            except (subprocess.SubprocessError, OSError):
                target.unlink(missing_ok=True)
                raise HTTPException(422, "Не удалось прочитать звуковую дорожку") from None
            except HTTPException:
                target.unlink(missing_ok=True)
                raise
            path.unlink()
            stored_name = target.name
    except Exception:
        path.unlink(missing_ok=True)
        raise
    if duration > settings.max_audio_duration_seconds:
        path.unlink(missing_ok=True)
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Длительность записи не должна превышать 90 минут")
    return original_name, stored_name, duration


def split_audio(path: Path, duration: int, chunk_seconds: int = 15 * 60) -> list[Path]:
    """Create ordered temporary MP3 chunks for providers with file-size limits."""
    directory = Path(tempfile.mkdtemp(prefix="ai-meeting-audio-"))
    chunks: list[Path] = []
    try:
        for start in range(0, duration, chunk_seconds):
            output = directory / f"part-{start:08d}.mp3"
            subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", str(start), "-t", str(chunk_seconds), "-i", str(path), "-acodec", "libmp3lame", str(output)],
                check=True,
                capture_output=True,
                timeout=180,
            )
            chunks.append(output)
        return chunks
    except (OSError, subprocess.SubprocessError) as exc:
        for chunk in chunks:
            chunk.unlink(missing_ok=True)
        directory.rmdir()
        raise RuntimeError("Не удалось разделить длинную аудиозапись на части") from exc


def audio_content_type(filename: str) -> str:
    return _AUDIO_MIME_TYPES.get(Path(filename).suffix.lower(), "application/octet-stream")
