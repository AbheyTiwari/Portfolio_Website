import logging

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded
from starlette.exceptions import HTTPException as StarletteHTTPException


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "-")


async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        {"error": "Invalid request", "request_id": _request_id(request)}, status_code=422
    )


async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    message = "Not found" if exc.status_code == 404 else "Request failed"
    return JSONResponse({"error": message, "request_id": _request_id(request)}, status_code=exc.status_code)


async def rate_limit_error_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    return JSONResponse(
        {"message": "You're sending messages too quickly. Please wait a moment and try again.",
         "request_id": _request_id(request)},
        status_code=429,
    )


async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logging.getLogger("app.errors").error(
        "unhandled_request_exception",
        extra={"error_type": type(exc).__name__, "event": "unhandled_exception"},
    )
    return JSONResponse(
        {"error": "Internal server error", "request_id": _request_id(request)}, status_code=500
    )
