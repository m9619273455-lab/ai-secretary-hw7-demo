from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import wave
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from uuid import uuid4

from fastapi import HTTPException, status

from .config import Settings


@dataclass(frozen=True)
class SavedVideo:
    original_name: str
    stored_name: str
    duration: int
    sha256: str


def _run_media_tool(command: list[str], timeout: int, failure: str) -> bytes:
    try:
        return subprocess.run(command, capture_output=True, check=True, timeout=timeout).stdout
    except OSError:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "FFmpeg или FFprobe недоступен для обработки видео"
        ) from None
    except subprocess.TimeoutExpired:
        raise HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, "Превышено время обработки видео") from None
    except subprocess.CalledProcessError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, failure) from None


def _extract_audio(
    source: Path, audio: Path, max_duration: int, *, ffprobe: str = "ffprobe", ffmpeg: str = "ffmpeg",
) -> int:
    limits = ["-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,webm"]
    invalid_video = "Не удалось прочитать видео. Проверьте, что файл MP4 или WebM не повреждён"
    probe = _run_media_tool([
        ffprobe, "-v", "error", *limits,
        "-show_entries", "format=format_name,duration:format_tags=major_brand:stream=codec_type:stream_disposition=attached_pic",
        "-of", "json", str(source),
    ], timeout=20, failure=invalid_video)
    try:
        info = json.loads(probe)
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, invalid_video) from None

    format_info = info.get("format", {})
    formats = format_info.get("format_name", "").split(",")
    if source.suffix == ".webm":
        with source.open("rb") as stream:
            matching_container = "webm" in formats and b"\x42\x82\x84webm" in stream.read(4096)
    else:
        brand = format_info.get("tags", {}).get("major_brand", "").strip().lower()
        matching_container = "mp4" in formats and bool(brand) and brand != "qt" and not brand.startswith("3g")
    if not matching_container:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Формат видео не соответствует расширению файла"
        )
    streams = info.get("streams", [])
    if not any(s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic") for s in streams):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "В файле нет видеодорожки")
    if not any(s.get("codec_type") == "audio" for s in streams):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "В видео нет звуковой дорожки")

    try:
        duration = float(format_info.get("duration", "nan"))
    except (TypeError, ValueError):
        duration = math.nan
    if not math.isfinite(duration) or duration <= 0:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Не удалось определить длительность видео")
    if duration > max_duration:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, f"Длительность видео превышает {max_duration} секунд")

    _run_media_tool([
        ffmpeg, "-nostdin", "-v", "error", "-xerror", "-threads", "1", *limits,
        "-i", str(source), "-map", "0:a:0", "-vn", "-t", str(max_duration),
        "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(audio),
    ], timeout=85, failure="Не удалось извлечь звук из видео")
    try:
        with wave.open(str(audio), "rb") as wav:
            if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (16000, 1, 2) or not wav.readframes(1):
                raise wave.Error("Unexpected WAV parameters or missing samples")
            return max(1, round(wav.getnframes() / wav.getframerate()))
    except (wave.Error, EOFError, OSError):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Извлечённое аудио не удалось прочитать") from None


def validate_video_input(name: str | None, size: int | None, max_bytes: int) -> tuple[str, str]:
    filename = PureWindowsPath(name or "")
    extension = filename.suffix.lower()
    if extension not in {".mp4", ".webm"}:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Поддерживаются только MP4 и WebM")
    stem = re.sub(r"[\x00-\x1f\x7f]", "_", filename.stem)
    original_name = stem[: 255 - len(filename.suffix)] + filename.suffix
    if size is not None and size > max_bytes:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, f"Видео превышает лимит {max_bytes / 1_000_000:g} МБ")
    if size == 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Видеофайл пуст")
    return original_name, extension


def save_video_audio(
    name: str | None, size: int | None, chunks: Iterable[bytes], settings: Settings,
    *, check_duplicate: Callable[[str], None],
) -> SavedVideo:
    original_name, extension = validate_video_input(name, size, settings.max_video_bytes)
    stored_name = f"{uuid4().hex}.wav"
    checksum = hashlib.sha256()
    try:
        with TemporaryDirectory(prefix=".video-", dir=settings.storage_dir) as folder:
            source = Path(folder) / f"input{extension}"
            audio = Path(folder) / "extracted.wav"
            written = 0
            with source.open("wb") as target:
                for chunk in chunks:
                    written += len(chunk)
                    if written > settings.max_video_bytes:
                        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE,
                                            f"Видео превышает лимит {settings.max_video_bytes / 1_000_000:g} МБ")
                    checksum.update(chunk)
                    target.write(chunk)
            if not written:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Видеофайл пуст")
            sha256 = checksum.hexdigest()
            check_duplicate(sha256)
            duration = _extract_audio(
                source, audio, settings.max_video_duration_seconds,
                ffprobe=settings.ffprobe_command, ffmpeg=settings.ffmpeg_command,
            )
            audio.replace(settings.storage_dir / stored_name)
    except OSError:
        (settings.storage_dir / stored_name).unlink(missing_ok=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Не удалось сохранить извлечённое аудио") from None
    return SavedVideo(original_name, stored_name, duration, sha256)
