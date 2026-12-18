import os
from urllib.parse import urlsplit

import certifi
import psycopg
from psycopg.rows import dict_row

BUILD = "HW7-02B.3"
MAX_BYTES = 100_000_000
MAX_DURATION = 300
EXTENSIONS = {"video/mp4": "mp4", "video/webm": "webm"}
TERMINAL = {"succeeded", "failed"}


def preview_enabled() -> bool:
    return os.getenv("VERCEL_ENV") == "preview" and os.getenv("HW7_PREVIEW_ENABLED") == "1"


class PreviewDatabaseConfigError(RuntimeError):
    pass


def connect():
    dsn = os.environ.get("HW7_PREVIEW_DATABASE_URL", "")
    if not dsn:
        raise PreviewDatabaseConfigError("dsn_missing")
    try:
        target = urlsplit(dsn)
        host = target.hostname or ""
    except ValueError:
        raise PreviewDatabaseConfigError("dsn_invalid") from None
    if target.scheme not in {"postgres", "postgresql"} or not host.endswith(".neon.tech"):
        raise PreviewDatabaseConfigError("dsn_invalid")
    if "-pooler." in host:
        raise PreviewDatabaseConfigError("dsn_pooled")
    if target.path != "/hw7_preview":
        raise PreviewDatabaseConfigError("dsn_wrong_database")
    # Session locks require a direct Neon endpoint.
    return psycopg.connect(
        dsn, connect_timeout=8, sslmode="verify-full", sslrootcert=certifi.where(),
        options="-c statement_timeout=8000", autocommit=True, row_factory=dict_row,
    )
