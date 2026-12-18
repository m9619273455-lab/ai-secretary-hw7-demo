from __future__ import annotations

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import Settings


class Base(DeclarativeBase):
    pass


def create_db_engine(settings: Settings):
    url = make_url(settings.database_url)
    connect_args = {"check_same_thread": False, "timeout": 30} if url.get_backend_name() == "sqlite" else {}
    return create_engine(url, connect_args=connect_args, pool_pre_ping=url.get_backend_name() != "sqlite",
                         hide_parameters=settings.public_demo)


def create_session_factory(engine):
    _ensure_compat_columns(engine)
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)


def _ensure_compat_columns(engine) -> None:
    """Add fields introduced after the initial local SQLite schema was created."""
    if engine.url.get_backend_name() != "sqlite":
        return
    columns = {column["name"] for column in inspect(engine).get_columns("meetings")}
    if "audio_duration_seconds" not in columns:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE meetings ADD COLUMN audio_duration_seconds INTEGER"))
    if "source_origin" not in columns:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE meetings ADD COLUMN source_origin VARCHAR(24)"))
