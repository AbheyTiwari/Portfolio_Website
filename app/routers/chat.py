import asyncio
import logging
import re
import unicodedata

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from slowapi import Limiter

from app.core.config import Settings

logger = logging.getLogger("app.chat")
SESSION_COOKIE = "portfolio_session"


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=500)

    @field_validator("message", mode="before")
    @classmethod
    def normalize_message(cls, value):
        if not isinstance(value, str):
            return value
        if any(unicodedata.category(char) == "Cc" for char in value):
            raise ValueError("Control characters are not allowed")
        return value.strip()


class ChatResponse(BaseModel):
    reply: str
    contact_intent_detected: bool = False


def create_chat_router(settings: Settings, limiter: Limiter) -> APIRouter:
    router = APIRouter()

    @router.post("/chat", response_model=ChatResponse, responses={429: {"description": "Rate limit exceeded"}})
    @limiter.limit(f"{settings.chat_rate_limit_per_hour}/hour")
    @limiter.limit(f"{settings.chat_rate_limit_per_minute}/minute")
    async def chat(request: Request, body: ChatRequest):
        store = request.app.state.session_store
        sid = request.state.session_id
        ai_service = request.app.state.ai_service

        published_prompt = request.app.state.content_service.prompt()
        if published_prompt and hasattr(ai_service, "system_prompt"):
            ai_service.system_prompt = published_prompt

        if not ai_service.configured:
            return ChatResponse(reply=ai_service.unavailable_reply())

        usage = request.app.state.gemini_usage
        if not usage.try_consume(settings.daily_gemini_limit):
            return JSONResponse(
                {"message": "Daily chat limit reached. Please try again tomorrow."}, status_code=429
            )

        store.append(sid, "user", body.message)
        history = store.history_snapshot(sid)
        logger.info(
            "chat_request_started",
            extra={"event": "chat_request_started", "input_length": len(body.message)},
        )
        try:
            reply_text = await ai_service.reply(history)
        except Exception as exc:
            store.remove_last_user_message(sid)
            logger.warning(
                "chat_provider_failed",
                extra={"event": "chat_provider_failed", "provider": "gemini", "error_type": type(exc).__name__},
            )
            return ChatResponse(reply=ai_service.connection_error_reply())

        contact_intent = "[CONTACT_INTENT]" in reply_text
        clean_reply = re.sub(r"\[CONTACT_INTENT\]", "", reply_text).strip()
        store.append(sid, "assistant", clean_reply)
        logger.info(
            "chat_request_completed",
            extra={"event": "chat_request_completed", "reply_length": len(clean_reply)},
        )
        if contact_intent and store.claim_notification(sid, daily_limit=5):
            sender = request.app.state.notification_sender
            asyncio.create_task(asyncio.to_thread(sender, body.message, clean_reply, settings))
        return ChatResponse(reply=clean_reply, contact_intent_detected=contact_intent)

    @router.delete("/chat/reset")
    def reset(request: Request):
        request.app.state.session_store.reset(request.state.session_id)
        return {"status": "conversation reset"}

    return router
