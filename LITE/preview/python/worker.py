import asyncio
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import UUID

from psycopg.types.json import Jsonb
from vercel import blob
from vercel.queue import Message, RetryAfter, subscribe

from media import VENDOR, MediaError, elapsed_ms, extract_audio, mock_summarize, mock_transcribe
from settings import MAX_BYTES, TERMINAL, connect, preview_enabled

TOPIC = "hw7-02b3-preview"
MAX_ATTEMPTS = 3


def log(job_id, event, **metrics):
    print(json.dumps({"job_id": str(job_id), "event": event, **metrics}), flush=True)


def lock_job(db, job_id):
    return db.execute(
        "SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS locked", (str(job_id),)
    ).fetchone()["locked"]


async def clean_object(db, job):
    await asyncio.wait_for(blob.delete_blob(job["pathname"]), timeout=15)
    db.execute("UPDATE hw7_preview_jobs SET cleaned_at = now() WHERE id = %s", (job["id"],))
    log(job["id"], "object_deleted")


async def download(job, source):
    limit = min(MAX_BYTES, job["expected_size"])
    size = 0
    checksum = hashlib.sha256()
    async with asyncio.timeout(65):
        async with blob.stream_blob(job["pathname"], access="private") as download_stream:
            with source.open("xb") as file:
                async for chunk in download_stream:
                    size += len(chunk)
                    if size > limit:
                        raise MediaError("size_mismatch")
                    file.write(chunk)
                    checksum.update(chunk)
    if size != job["expected_size"]:
        raise MediaError("size_mismatch")
    return size, checksum.hexdigest()


async def process(job, attempt):
    if job["scenario"] == "retry" and attempt == 1:
        raise RuntimeError("controlled_retry")
    if job["scenario"] == "long":
        await asyncio.sleep(70)
    start = monotonic()
    with TemporaryDirectory(prefix="hw7-02b3-", dir="/tmp") as directory:
        source = Path(directory) / "input.video"
        audio = Path(directory) / "audio.wav"
        size, checksum = await download(job, source)
        download_ms = elapsed_ms(start)
        result = await asyncio.to_thread(
            extract_audio, source, audio, job["media_type"], VENDOR / "ffmpeg", VENDOR / "ffprobe"
        )
        transcript = mock_transcribe(audio)
        result.update(mock_summarize(transcript))
    return transcript, {**result, "sha256": checksum, "input_bytes": size, "download_ms": download_ms}


async def run_delivery(message, job_id):
    count = message.metadata.delivery_count
    with connect() as db:
        if not lock_job(db, job_id):
            raise RetryAfter(15)
        job = db.execute(
            "SELECT *, expires_at <= now() AS expired FROM hw7_preview_jobs WHERE id = %s", (job_id,)
        ).fetchone()
        if job is None or job["state"] == "awaiting_upload":
            return
        db.execute("""
            INSERT INTO hw7_preview_deliveries (job_id, message_id, delivery_count)
            VALUES (%s, %s, %s) ON CONFLICT DO NOTHING
            """, (job_id, message.message_id, count))
        log(job_id, "delivery", message_id=message.message_id, delivery_count=count)
        if job["state"] in TERMINAL:
            if job["cleaned_at"] is None:
                await clean_object(db, job)
            return
        attempt = db.execute("""
            UPDATE hw7_preview_jobs SET attempts = attempts + 1, state = 'running',
                accepted_at = COALESCE(accepted_at, now()), message_id = COALESCE(message_id, %s),
                started_at = COALESCE(started_at, now()), error_code = NULL, updated_at = now()
            WHERE id = %s RETURNING attempts
            """, (message.message_id, job_id)).fetchone()["attempts"]
        try:
            if job["expired"]:
                raise MediaError("upload_expired")
            if attempt > MAX_ATTEMPTS:
                raise MediaError("attempts_exhausted")
            transcript, result = await process(job, attempt)
        except MediaError as error:
            error_code = str(error)
        except Exception:
            error_code = "controlled_retry" if job["scenario"] == "retry" and attempt == 1 else "processing_unavailable"
            if max(count, attempt) < MAX_ATTEMPTS:
                db.execute("""
                    UPDATE hw7_preview_jobs SET state = 'retry', error_code = %s, updated_at = now() WHERE id = %s
                    """, (error_code, job_id))
                log(job_id, "retry", code=error_code)
                raise RetryAfter(15) from None
        else:
            db.execute("""
                UPDATE hw7_preview_jobs SET state = 'succeeded', transcript = %s, result = %s,
                    mock_transcriptions = 1, mock_summaries = 1, finished_at = now(), updated_at = now()
                WHERE id = %s
                """, (transcript, Jsonb(result), job_id))
            log(job_id, "succeeded", attempts=attempt, mock_transcriptions=1, mock_summaries=1)
            await clean_object(db, job)
            return
        db.execute("""
            UPDATE hw7_preview_jobs SET state = 'failed', error_code = %s, finished_at = now(), updated_at = now()
            WHERE id = %s
            """, (error_code, job_id))
        log(job_id, "failed", code=error_code, attempts=attempt)
        await clean_object(db, job)


@subscribe(topic=TOPIC, consumer_group="hw7-02b3-worker", max_concurrency=1, max_attempts=MAX_ATTEMPTS, retry_after=15)
async def receive(message: Message[dict[str, str]]) -> None:
    if not preview_enabled():
        return
    payload = message.payload
    if set(payload) != {"id", "stage"} or payload["stage"] != "extract":
        return
    try:
        job_id = UUID(payload["id"])
    except (TypeError, ValueError):
        return
    try:
        await run_delivery(message, job_id)
    except RetryAfter:
        raise
    except Exception:
        log(job_id, "worker_infrastructure_error")
        raise RetryAfter(15) from None
