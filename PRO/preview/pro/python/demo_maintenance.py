"""Expire abandoned public uploads and unstarted reservations."""

import hmac
import os

from fastapi import HTTPException, Request
from sqlalchemy import and_, delete, or_, select

from app.demo_budget import DemoTraffic, DemoUploadGrant
from app.models import CloudJob, utcnow


def maintain(app, cloud):
    budget = app.state.demo
    budget.expire()
    expired = utcnow()
    with budget.control() as (db, _):
        db.execute(delete(DemoTraffic).where(DemoTraffic.expires_at <= expired))
        db.execute(delete(DemoUploadGrant).where(
            DemoUploadGrant.expires_at <= expired,
            DemoUploadGrant.job_id.not_in(select(CloudJob.id).where(
                or_(CloudJob.cleaned_at.is_(None), CloudJob.expires_at > expired))),
        ))
        jobs = list(db.scalars(select(CloudJob.id).where(
            or_(
                (CloudJob.expires_at <= expired) & CloudJob.state.not_in(("done", "failed")),
                and_(
                    CloudJob.cleaned_at.is_(None), CloudJob.state.in_(("done", "failed")),
                    or_(CloudJob.pathname.is_not(None), CloudJob.state == "failed"),
                    or_(CloudJob.expires_at <= expired, CloudJob.id.in_(
                        select(DemoUploadGrant.job_id).where(DemoUploadGrant.expires_at <= expired))),
                ),
            ),
        ).limit(50)))
    for job_id in jobs:
        cloud.expire_job(budget, job_id)


def mount_maintenance(app, cloud):
    @app.get("/api/demo/maintenance", include_in_schema=False)
    def maintenance(request: Request):
        secret = os.getenv("CRON_SECRET", "")
        offered = request.headers.get("authorization", "")
        if (len(secret) < 16 or not offered.isascii()
                or not hmac.compare_digest(offered, f"Bearer {secret}")):
            raise HTTPException(404)
        maintain(app, cloud)
        return {"ok": True}
