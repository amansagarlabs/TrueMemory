"""Safe preflight logging outside CORS so handled OPTIONS are observable."""
import logging
from uuid import uuid4

from services.safe_logging import redact_text

logger = logging.getLogger("TrueMemory.preflight")


class PreflightObservability:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "OPTIONS":
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers", []))
        candidate = headers.get(b"x-request-id", b"").decode("latin-1")
        request_id = candidate if candidate and len(candidate) <= 128 and all(
            char.isascii() and (char.isalnum() or char in "-_.") for char in candidate
        ) else str(uuid4())
        scope.setdefault("state", {})["request_id"] = request_id
        origin = headers.get(b"origin", b"").decode("latin-1")
        status = 500

        async def response_send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                response_headers = [(key, value) for key, value in message.get("headers", []) if key.lower() != b"x-request-id"]
                response_headers.append((b"x-request-id", request_id.encode("ascii")))
                message = {**message, "headers": response_headers}
            await send(message)

        try:
            await self.app(scope, receive, response_send)
        finally:
            logger.info("preflight_complete", extra={
                "method": "OPTIONS", "path": redact_text(scope["path"]),
                "origin": redact_text(origin).replace("\r", "").replace("\n", "")[:512],
                "status": status, "request_id": request_id,
            })
