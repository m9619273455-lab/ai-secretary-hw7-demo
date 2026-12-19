import asyncio
import logging
from uuid import UUID

from vercel.queue import Message, RetryAfter, subscribe

from index import app
from preview_profile import DEMO, DEMO_CHECK, PREFIX, TOPIC
from runtime import cloud, enabled


logger = logging.getLogger("hw7.pro.worker")
MAX_ATTEMPTS = 8 if DEMO else 4


@subscribe(topic=TOPIC, consumer_group=f"{PREFIX}-worker", max_concurrency=1, max_attempts=MAX_ATTEMPTS, retry_after=15)
async def receive(message: Message[dict[str, str]]) -> None:
    if not enabled():
        return
    try:
        job_id = str(UUID(message.payload["id"]))
    except (AttributeError, KeyError, TypeError, ValueError):
        return
    try:
        if DEMO:
            handled = await asyncio.to_thread(consume_demo, job_id,
                                              last_attempt=message.metadata.delivery_count >= MAX_ATTEMPTS)
        else:
            handled = await consume_preview(job_id, message.metadata.delivery_count >= MAX_ATTEMPTS)
    except Exception:
        logger.warning("Preview delivery failed for job %s", job_id)
        raise RetryAfter(15) from None
    if not handled:
        raise RetryAfter(15)


def consume_demo(job_id, last_attempt):
    if DEMO_CHECK:
        from demo_check import measure_scratch

        with measure_scratch(job_id):
            return cloud.consume(app, job_id, last_attempt=last_attempt)
    return cloud.consume(app, job_id, last_attempt=last_attempt)


async def consume_preview(job_id, last_attempt):
    from preview_profile import LIVE

    if not LIVE:
        return await asyncio.to_thread(cloud.consume, app, job_id, last_attempt=last_attempt)
    from live import active_job

    token = active_job.set(job_id)
    try:
        return await asyncio.to_thread(cloud.consume, app, job_id, last_attempt=last_attempt)
    finally:
        active_job.reset(token)
