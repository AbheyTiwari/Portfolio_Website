import asyncio
import base64
import logging
import re
import secrets
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles

from app.core.config import Settings, get_settings
from app.core.errors import (
    http_error_handler,
    rate_limit_error_handler,
    unhandled_error_handler,
    validation_error_handler,
)
from app.core.logging import RequestIDMiddleware, configure_logging
from app.core.rate_limit import create_limiter
from app.core.security import SecurityHeadersMiddleware
from app.db.session import create_database_engine
from app.models.content import MediaAsset
from app.routers.chat import SESSION_COOKIE, create_chat_router
from app.routers.admin import router as admin_router
from app.routers.health import router as health_router
from app.services.ai import AIService
from app.services.content import ContentService
from app.services.email import send_notification
from app.services.sessions import DailyGeminiUsage, SessionMiddleware, SessionStore

ROOT_DIR = Path(__file__).resolve().parents[1]
STATIC_DIR = ROOT_DIR / "public"
_UNSET = object()


def create_app(
    settings: Settings | None = None,
    *,
    ai_service=None,
    session_store: SessionStore | None = None,
    db_engine: Engine | None | object = _UNSET,
    notification_sender: Callable | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging()
    logger = logging.getLogger("app")
    store = session_store or SessionStore(
        ttl_seconds=settings.session_ttl_seconds,
        max_sessions=settings.max_sessions,
        max_messages=settings.max_history_messages,
    )
    engine = create_database_engine(settings) if db_engine is _UNSET else db_engine
    limiter = create_limiter()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        async def cleanup_loop():
            while True:
                await asyncio.sleep(60)
                store.cleanup()

        cleanup_task = asyncio.create_task(cleanup_loop())
        try:
            yield
        finally:
            cleanup_task.cancel()
            with suppress(asyncio.CancelledError):
                await cleanup_task
            if engine is not None:
                await asyncio.to_thread(engine.dispose)

    application = FastAPI(
        title="Portfolio API",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    application.state.settings = settings
    application.state.session_store = store
    application.state.ai_service = ai_service if ai_service is not None else AIService(settings)
    application.state.db_engine = engine
    application.state.content_service = ContentService(engine, settings)
    application.state.templates = Jinja2Templates(directory=str(ROOT_DIR / "app" / "templates"))
    application.state.gemini_usage = DailyGeminiUsage()
    application.state.notification_sender = notification_sender or send_notification
    application.state.limiter = limiter
    application.state.logger = logger

    application.add_exception_handler(RequestValidationError, validation_error_handler)
    application.add_exception_handler(StarletteHTTPException, http_error_handler)
    application.add_exception_handler(RateLimitExceeded, rate_limit_error_handler)
    application.add_exception_handler(Exception, unhandled_error_handler)

    # Middleware uses inline style attributes and runtime style updates already present in the page.
    # Therefore style-src 'unsafe-inline' remains required; script-src does not allow inline scripts.
    application.add_middleware(
        SecurityHeadersMiddleware,
        analytics_script_url=settings.analytics_script_url,
        analytics_api_origin=settings.analytics_api_origin,
    )
    application.add_middleware(
        SessionMiddleware,
        store=store,
        cookie_name=SESSION_COOKIE,
        ttl_seconds=settings.session_ttl_seconds,
    )
    application.add_middleware(RequestIDMiddleware)

    application.include_router(health_router)
    application.include_router(create_chat_router(settings, limiter))
    application.include_router(admin_router)

    @application.get("/", include_in_schema=False)
    def home(request: Request):
        nonce = base64.b64encode(secrets.token_bytes(18)).decode("ascii")
        request.state.csp_nonce = nonce
        content, etag, not_modified = request.app.state.content_service.home(
            request.headers.get("if-none-match"), nonce
        )
        headers = {"ETag": etag} if etag else {}
        if not_modified:
            return Response(status_code=304, headers=headers)
        return HTMLResponse(content, headers=headers)

    @application.get("/index.html", include_in_schema=False)
    def index_redirect():
        return RedirectResponse("/", status_code=301)

    @application.get("/robots.txt", include_in_schema=False)
    def robots(request: Request):
        return PlainTextResponse(request.app.state.content_service.robots())

    @application.get("/sitemap.xml", include_in_schema=False)
    def sitemap(request: Request):
        return Response(request.app.state.content_service.sitemap(), media_type="application/xml")

    @application.get("/media/{filename}", include_in_schema=False)
    def media(filename: str, request: Request):
        match = re.fullmatch(r"([a-f0-9]{64})\.webp", filename)
        engine = request.app.state.db_engine
        if not match or engine is None:
            return Response(status_code=404)
        with Session(engine) as db:
            asset = db.scalar(select(MediaAsset).where(MediaAsset.sha256 == match.group(1)))
        if asset is None:
            return Response(status_code=404)
        etag = f'"{asset.sha256}"'
        headers = {
            "Cache-Control": "public, max-age=31536000, immutable",
            "ETag": etag,
        }
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        return Response(asset.data, media_type="image/webp", headers=headers)

    @application.get("/Abhey_Tiwari_CV 5.pdf", include_in_schema=False)
    @application.get("/Abhey_Tiwari_CV_5.pdf", include_in_schema=False)
    def legacy_resume_redirect():
        return RedirectResponse("/abhey-tiwari-resume.pdf", status_code=301)

    application.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
    return application


app = create_app()
