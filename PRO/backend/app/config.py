from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.engine import URL


ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")
DEFAULT_OPENAI_TEXT_MODEL = "gpt-6.1-terra"


@dataclass(frozen=True)
class Settings:
    database_url: str | URL
    storage_dir: Path
    openai_api_key: str | None
    openai_text_model: str
    session_cookie_secure: bool
    frontend_origin: str
    openai_transcription_model: str = "gpt-4o-mini-transcribe"
    session_days: int = 7
    max_text_chars: int = 200_000
    max_document_bytes: int = 20 * 1024 * 1024
    max_audio_bytes: int = 100 * 1024 * 1024
    max_audio_duration_seconds: int = 90 * 60
    max_video_bytes: int = 100_000_000
    max_video_duration_seconds: int = 300
    ffprobe_command: str = "ffprobe"
    ffmpeg_command: str = "ffmpeg"
    public_demo: bool = False


def get_settings() -> Settings:
    return Settings(
        database_url="sqlite:///" + (ROOT / "storage" / "hw7.db").as_posix(),
        storage_dir=ROOT / "storage" / "uploads",
        # HW7-02A is offline even on machines with shared API credentials.
        openai_api_key=None,
        openai_text_model=os.getenv("OPENAI_TEXT_MODEL", "").strip() or DEFAULT_OPENAI_TEXT_MODEL,
        session_cookie_secure=os.getenv("HW7_SESSION_COOKIE_SECURE", "false").lower() == "true",
        frontend_origin=os.getenv("HW7_FRONTEND_ORIGIN", "http://127.0.0.1:5173"),
    )
