import asyncio
import sys
from uuid import UUID

from settings import TERMINAL, connect, preview_enabled
from worker import clean_object, lock_job


async def cleanup(job_id):
    if not preview_enabled():
        raise SystemExit("Cleanup requires the isolated Preview configuration")
    with connect() as db:
        if not lock_job(db, job_id):
            raise SystemExit("Job is active")
        job = db.execute(
            "SELECT *, expires_at <= now() AS expired FROM hw7_preview_jobs WHERE id = %s", (job_id,)
        ).fetchone()
        if job is None or not (job["expired"] or job["state"] in TERMINAL):
            raise SystemExit("Job is missing or has not expired")
        if job["state"] not in TERMINAL:
            db.execute("""
                UPDATE hw7_preview_jobs SET state = 'failed', error_code = 'upload_expired',
                    finished_at = now(), updated_at = now() WHERE id = %s
                """, (job_id,))
        try:
            await clean_object(db, job)
        except Exception:
            raise SystemExit("Could not confirm Blob cleanup") from None


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python cleanup.py JOB_UUID")
    asyncio.run(cleanup(UUID(sys.argv[1])))
