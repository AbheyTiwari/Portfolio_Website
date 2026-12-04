import contextvars
import json
import logging
import re
import sys
from datetime import datetime, timezone
from uuid import uuid4

from starlette.types import ASGIApp, Message, Receive, Scope, Send


request_id_context: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")
_REQUEST_ID_PATTERN = re.compile(r"^[A-Fa-f0-9-]{1,64}$")
_logging_configured = False


class JsonFormatter(logging.Formatter):
    """Emit structured logs while limiting fields to non-sensitive metadata."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname.lower(),
            "logger": record.name,
            "request_id": getattr(record, "request_id", request_id_context.get()),
            # Avoid serializing arbitrary third-party log messages, which may contain payload data.
            "message": getattr(record, "event", record.name),
        }
        for key in ("event", "error_type", "provider", "input_length", "reply_length", "status_code"):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


class RequestContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "request_id"):
            record.request_id = request_id_context.get()
        return True


def configure_logging() -> None:
    global _logging_configured
    if _logging_configured:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RequestContextFilter())
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    _logging_configured = True


class RequestIDMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        supplied = headers.get(b"x-request-id", b"").decode("latin-1")
        request_id = supplied if _REQUEST_ID_PATTERN.fullmatch(supplied) else uuid4().hex
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        token = request_id_context.set(request_id)
        response_started = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                outgoing = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"x-request-id"]
                outgoing.append((b"x-request-id", request_id.encode("ascii")))
                message = {**message, "headers": outgoing}
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception as exc:
            logging.getLogger("app.errors").error(
                "unhandled_request_exception",
                extra={"error_type": type(exc).__name__, "event": "unhandled_exception"},
            )
            if response_started:
                raise
            from starlette.responses import JSONResponse

            response = JSONResponse(
                {"error": "Internal server error", "request_id": request_id}, status_code=500
            )
            await response(scope, receive, send_with_request_id)
        finally:
            request_id_context.reset(token)
