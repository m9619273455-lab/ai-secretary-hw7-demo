import logging
import os
from uuid import uuid4

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from vercel.blob.errors import BlobError

from app.main import create_app
from preview_profile import DEMO, DEMO_CHECK, LIVE
from runtime import OfflinePreview, cloud, enabled, settings


logger = logging.getLogger("hw7.pro.preview")


def build_app():
    if not enabled():
        return FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    if DEMO_CHECK:
        from demo_check import FixtureClient

        application = create_app(settings(), cloud=cloud, initialize=False, demo_client=FixtureClient())
    else:
        key = os.getenv("HW7_DEMO_OPENAI_API_KEY", "").strip() if DEMO else None
        # Missing dedicated key leaves all paid routes closed and history usable.
        application = create_app(settings(), None if LIVE or DEMO else OfflinePreview(), cloud=cloud,
                                 initialize=False, demo_key=key if key and key.startswith("sk-") else None)
    if DEMO and not DEMO_CHECK:
        from demo_maintenance import mount_maintenance
        mount_maintenance(application, cloud)
    if LIVE:
        from live import LiveLedger, LiveProvider

        key = os.getenv("HW7_LIVE_OPENAI_API_KEY", "").strip()
        hostname = os.getenv("VERCEL_URL", "")
        ledger = LiveLedger(application.state.session_factory, hostname)
        if key and hostname:
            application.state.ai_provider = LiveProvider(key, ledger)

        @application.middleware("http")
        async def closed_pilot(request, call_next):
            if (request.method == "POST" and request.url.path in {"/api/cloud/uploads", "/api/cloud/import-video"}
                    and (not key or not hostname or not ledger.enabled())):
                return JSONResponse({"detail": "Контрольный LIVE-прогон закрыт"}, status_code=503,
                                    headers={"Cache-Control": "no-store"})
            return await call_next(request)

    @application.exception_handler(BlobError)
    @application.exception_handler(SQLAlchemyError)
    async def unavailable(request, error):
        request_id = uuid4().hex
        logger.warning("Preview unavailable category=%s request_id=%s", type(error).__name__, request_id)
        return JSONResponse({"detail": "Хранилище временно недоступно"}, status_code=503,
                            headers={"X-HW7-Request-Id": request_id, "Cache-Control": "no-store"})

    return application


app = build_app()
