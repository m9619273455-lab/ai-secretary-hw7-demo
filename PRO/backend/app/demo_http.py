"""Public HTTP admission. Storage uploads use separate owner-scoped Blob tokens."""

import hashlib
from ipaddress import ip_address

from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.concurrency import run_in_threadpool

from .demo_budget import DemoDenied

BODY_LIMIT = 96 * 1024


class DemoHTTP:
    def __init__(self, app, *, budget, hosted):
        self.app, self.budget, self.hosted = app, budget, hosted

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith("/api/"):
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        method = scope["method"]
        if method not in {"GET", "HEAD", "OPTIONS"}:
            expected = headers.get("host")
            origin = headers.get("origin")
            if origin and origin not in {f"https://{expected}", f"http://{expected}" if not self.hosted else ""}:
                return await self.reject(scope, receive, send, 403, "Недопустимый источник запроса")
        try:
            await run_in_threadpool(self.rate, scope, headers, path)
        except DemoDenied as error:
            return await self.reject(scope, receive, send, error.status, str(error))
        if method in {"POST", "PUT", "PATCH"}:
            body = bytearray()
            while True:
                event = await receive()
                if event["type"] != "http.request":
                    return
                body.extend(event.get("body", b""))
                if len(body) > BODY_LIMIT:
                    return await self.reject(scope, receive, send, 413, "Запрос превышает допустимый размер")
                if not event.get("more_body"):
                    break
            original_receive = receive
            received = False

            async def read_once():
                nonlocal received
                if not received:
                    received = True
                    return {"type": "http.request", "body": bytes(body), "more_body": False}
                return await original_receive()

            receive = read_once
        await self.app(scope, receive, send)

    def rate(self, scope, headers, path):
        client = scope.get("client")
        value = headers.get("x-vercel-forwarded-for", "") if self.hosted else (client[0] if client else "")
        try:
            identity = str(ip_address(value))
        except ValueError:
            identity = "unknown"
        key = hashlib.sha256(identity.encode()).hexdigest()[:32]
        if path == "/api/auth/register":
            self.budget.traffic(f"register:{key}", 1, 4, 3600)
            self.budget.traffic("register-global", 1, 100, 86400)
        elif path == "/api/auth/login":
            self.budget.traffic(f"login:{key}", 1, 12, 300)
        elif path.endswith(("/source", "/export")):
            self.budget.traffic(f"media:{key}", 1, 40, 600)
        else:
            self.budget.traffic(f"api:{key}", 1, 90, 60)

    @staticmethod
    async def reject(scope, receive, send, status, message):
        response = JSONResponse({"detail": message}, status_code=status, headers={"Cache-Control": "no-store"})
        await response(scope, receive, send)
