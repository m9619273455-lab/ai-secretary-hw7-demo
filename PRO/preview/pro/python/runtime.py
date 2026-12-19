import os
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from urllib.parse import urlsplit

import certifi
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from vercel.blob.sync import BlobNotFoundError, delete_blob, put_blob, stream_blob
from vercel.queue.sync import send

from app.ai import Detection, StructuredResult
from app.cloud import CloudRuntime
from app.config import get_settings
from packed_media import tool_launchers
from preview_profile import DATABASE, DEMO, DEMO_CHECK, LIVE, PREFIX, TOPIC

VENDOR = Path(__file__).resolve().parent / "vendor"


def enabled():
    if DEMO_CHECK:
        return os.getenv("VERCEL_ENV") == "preview" and os.getenv("HW7_DEMO_CHECK_ENABLED") == "1"
    if DEMO:
        return os.getenv("VERCEL_ENV") == "production" and os.getenv("HW7_PUBLIC_DEMO_ENABLED") == "1"
    return os.getenv("VERCEL_ENV") == "preview" and os.getenv("HW7_PRO_PREVIEW_ENABLED") == "1"


def settings():
    configured = os.getenv("HW7_DEMO_DATABASE_URL" if DEMO else "HW7_PREVIEW_DATABASE_URL", "")
    expected = DATABASE if DEMO else "hw7_preview"
    try:
        endpoint = urlsplit(configured)
        hostname = endpoint.hostname or ""
        if (endpoint.scheme not in {"postgres", "postgresql"} or not hostname.endswith(".neon.tech")
                or "-pooler." in hostname or endpoint.path != f"/{expected}"):
            raise ValueError
        dsn = make_url(configured).set(drivername="postgresql+psycopg", database=DATABASE, query={
            "sslmode": "verify-full", "sslrootcert": certifi.where(),
            "connect_timeout": "8", "options": "-c statement_timeout=8000",
        })
    except (ValueError, TypeError, ArgumentError):
        raise RuntimeError("Preview database configuration is invalid") from None
    defaults = get_settings()
    media_tools = tool_launchers(VENDOR) if DEMO else VENDOR
    return replace(
        defaults, database_url=dsn, storage_dir=Path(gettempdir()) / PREFIX,
        max_video_duration_seconds=90 if LIVE else defaults.max_video_duration_seconds,
        max_audio_duration_seconds=300 if DEMO else defaults.max_audio_duration_seconds,
        max_audio_bytes=100_000_000 if DEMO else defaults.max_audio_bytes,
        max_document_bytes=2_000_000 if DEMO else defaults.max_document_bytes,
        max_text_chars=9000 if DEMO else defaults.max_text_chars,
        public_demo=DEMO,
        session_cookie_secure=True, openai_api_key=None,
        ffprobe_command=str(media_tools / "ffprobe"), ffmpeg_command=str(media_tools / "ffmpeg"),
    )


class PrivateBlob:
    @staticmethod
    def validate(name):
        if not name.startswith(f"{PREFIX}/") or ".." in name or "://" in name:
            raise ValueError("Invalid private object name")

    @contextmanager
    def local_file(self, name):
        self.validate(name)
        with TemporaryDirectory(prefix="hw7-blob-") as temporary:
            target = Path(temporary) / Path(name).name
            with stream_blob(name, access="private") as download, target.open("xb") as out:
                size = 0
                for chunk in download:
                    size += len(chunk)
                    if size > 100_000_000:
                        raise ValueError("Private object exceeds size limit")
                    out.write(chunk)
            yield target

    def put(self, name, path, media_type):
        self.validate(name)
        with path.open("rb") as source:
            put_blob(name, source, content_length=path.stat().st_size, content_type=media_type,
                     access="private", allow_overwrite=True)

    def discard(self, name):
        self.validate(name)
        try:
            delete_blob(name)
        except BlobNotFoundError:
            pass


def publish(job_id):
    send(TOPIC, {"id": job_id}, idempotency_key=f"{PREFIX}-{job_id}", retention=timedelta(hours=1))


class OfflinePreview:
    def detect_type(self, text, context):
        return Detection(meeting_type="work_planning", confidence="high", explanation="Тип задан офлайн-заглушкой Preview")

    def transcribe(self, audio_path, duration_seconds):
        return "Тестовый текст защищённого Preview. Решений и поручений в этой заглушке нет."

    def analyze(self, text, meeting_type, context):
        return StructuredResult(title="Офлайн-проверка Preview", meeting_type=meeting_type,
                                summary="Результат тестовой заглушки Preview.",
                                warnings=["Офлайн-заглушка. Реальный анализ не выполнялся."]).model_dump()


if LIVE:
    from live import CASES

cloud = CloudRuntime(PrivateBlob(), publish, prefix=PREFIX, allowed_videos=frozenset(CASES) if LIVE else None)
