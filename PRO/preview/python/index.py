import logging
import re
from typing import Literal
from uuid import UUID, uuid4

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from settings import BUILD, EXTENSIONS, MAX_BYTES, PreviewDatabaseConfigError, connect, preview_enabled


logger = logging.getLogger("hw7.preview")


def database_error(error: Exception) -> tuple[str, str]:
    if isinstance(error, PreviewDatabaseConfigError):
        category = error.args[0]
        if category not in {"dsn_missing", "dsn_invalid", "dsn_pooled", "dsn_wrong_database"}:
            category = "dsn_invalid"
        return category, "-"
    if not isinstance(error, psycopg.Error):
        return "runtime", "-"

    sqlstate = error.sqlstate or ""
    if re.fullmatch(r"[0-9A-Z]{5}", sqlstate):
        category = {"28": "authentication", "08": "connection"}.get(sqlstate[:2], "database")
        return {"42501": "permission", "42P01": "table_missing", "3D000": "database_missing"}.get(
            sqlstate, category,
        ), sqlstate

    # libpq can omit SQLSTATE for failures before a connection is established.
    message = str(error).lower()
    for category, patterns in (
        ("tls_certificate", ("certificate verify failed", "root certificate", "server certificate")),
        ("tls_handshake", ("ssl error", "ssl handshake", "channel binding", "ssl support")),
        ("authentication", ("password authentication failed", "no password supplied", "sasl authentication")),
        ("timeout", ("timeout expired", "connection timed out")),
        ("dns", ("could not translate host name", "name or service not known")),
        ("connection_option", ("invalid connection option", "invalid connection string")),
        ("connection", ("connection refused", "network is unreachable")),
    ):
        if any(pattern in message for pattern in patterns):
            return category, "-"
    return "database", "-"


def require_preview():
    if not preview_enabled():
        raise HTTPException(404)


app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, dependencies=[Depends(require_preview)])


@app.middleware("http")
async def no_store(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(psycopg.Error)
@app.exception_handler(RuntimeError)
async def unavailable(request: Request, error: Exception):
    request_id = uuid4().hex
    stage = getattr(request.state, "database_stage", "request")
    if isinstance(error, PreviewDatabaseConfigError):
        stage = "configuration"
    category, sqlstate = database_error(error)
    logger.warning("preview_state_unavailable stage=%s category=%s sqlstate=%s request_id=%s",
                   stage, category, sqlstate, request_id)
    return JSONResponse({"detail": "preview_state_unavailable"}, status_code=503,
                        headers={"X-HW7-Request-Id": request_id})


class UploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    media_type: Literal["video/mp4", "video/webm"]
    size: int = Field(gt=0, le=MAX_BYTES, strict=True)
    scenario: Literal["normal", "retry", "long"] = "normal"


@app.get("/api/preview/python")
def health():
    return {"build": BUILD, "runtime": "fastapi", "mode": "MOCK"}


@app.post("/api/preview/jobs", status_code=201)
def create_job(upload: UploadRequest, request: Request):
    job_id = uuid4()
    pathname = f"hw7-02b3/{job_id}.{EXTENSIONS[upload.media_type]}"
    request.state.database_stage = "connect"
    with connect() as db:
        request.state.database_stage = "insert"
        db.execute(
            "INSERT INTO hw7_preview_jobs (id, pathname, media_type, expected_size, scenario) VALUES (%s,%s,%s,%s,%s)",
            (job_id, pathname, upload.media_type, upload.size, upload.scenario),
        )
    return {"id": job_id, "pathname": pathname}


@app.get("/api/preview/jobs/{job_id}")
def status(job_id: UUID, request: Request):
    request.state.database_stage = "connect"
    with connect() as db:
        request.state.database_stage = "select"
        job = db.execute("""
            SELECT id, state, accepted_at, started_at, finished_at, cleaned_at, error_code,
                   attempts, mock_transcriptions, mock_summaries, transcript, result
            FROM hw7_preview_jobs WHERE id = %s
            """, (job_id,)).fetchone()
    if job is None:
        raise HTTPException(404)
    return job
