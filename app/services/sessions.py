import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class SessionEntry:
    history: list[dict[str, str]] = field(default_factory=list)
    last_seen: float = 0.0


class SessionStore:
    """Bounded in-memory conversation state and notification quotas."""

    def __init__(self, ttl_seconds: int = 1800, max_sessions: int = 1000, max_messages: int = 20):
        self.ttl_seconds = ttl_seconds
        self.max_sessions = max_sessions
        self.max_messages = max_messages
        self.sessions: OrderedDict[str, SessionEntry] = OrderedDict()
        self.notification_counts: dict[str, int] = {}
        self.notification_day = datetime.now(timezone.utc).date()
        self._daily_notifications = 0
        self._lock = threading.RLock()

    def cleanup(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
            self._reset_notification_day()
            expired = [
                sid
                for sid, entry in self.sessions.items()
                if now - entry.last_seen >= self.ttl_seconds
            ]
            for sid in expired:
                self.sessions.pop(sid, None)
                self.notification_counts.pop(sid, None)

    def get_or_create(self, sid: str | None, now: float | None = None) -> tuple[str, SessionEntry]:
        now = time.monotonic() if now is None else now
        with self._lock:
            self.cleanup(now)
            entry = self.sessions.get(sid) if sid else None
            if entry is not None and now - entry.last_seen >= self.ttl_seconds:
                self.sessions.pop(sid, None)
                self.notification_counts.pop(sid, None)
                entry = None
            if entry is None:
                sid = secrets.token_urlsafe(32)
                entry = SessionEntry(last_seen=now)
                self.sessions[sid] = entry
                while len(self.sessions) > self.max_sessions:
                    oldest_sid, _ = self.sessions.popitem(last=False)
                    self.notification_counts.pop(oldest_sid, None)
            else:
                entry.last_seen = now
                self.sessions.move_to_end(sid)
            return sid, entry

    def append(self, sid: str, role: str, text: str) -> None:
        with self._lock:
            entry = self.sessions[sid]
            entry.history.append({"role": role, "text": text})
            if len(entry.history) > self.max_messages:
                del entry.history[:-self.max_messages]

    def remove_last_user_message(self, sid: str) -> None:
        with self._lock:
            history = self.sessions[sid].history
            if history and history[-1]["role"] == "user":
                history.pop()

    def history_snapshot(self, sid: str) -> list[dict[str, str]]:
        with self._lock:
            return list(self.sessions[sid].history[-self.max_messages:])

    def reset(self, sid: str) -> None:
        with self._lock:
            self.sessions[sid].history.clear()

    def claim_notification(self, sid: str, daily_limit: int = 5) -> bool:
        with self._lock:
            self._reset_notification_day()
            if self.notification_counts.get(sid, 0) >= 1 or self._daily_notifications >= daily_limit:
                return False
            self.notification_counts[sid] = 1
            self._daily_notifications += 1
            return True

    def _reset_notification_day(self) -> None:
        today = datetime.now(timezone.utc).date()
        if today != self.notification_day:
            self.notification_day = today
            self.notification_counts.clear()
            self._daily_notifications = 0


class DailyGeminiUsage:
    def __init__(self):
        self.day = datetime.now(timezone.utc).date()
        self.calls = 0
        self._lock = threading.Lock()

    def try_consume(self, limit: int) -> bool:
        with self._lock:
            today = datetime.now(timezone.utc).date()
            if today != self.day:
                self.day, self.calls = today, 0
            if self.calls >= limit:
                return False
            self.calls += 1
            return True


class SessionMiddleware:
    def __init__(self, app, store: SessionStore, cookie_name: str, ttl_seconds: int):
        self.app = app
        self.store = store
        self.cookie_name = cookie_name
        self.ttl_seconds = ttl_seconds

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        from starlette.requests import Request

        incoming_sid = Request(scope).cookies.get(self.cookie_name)
        sid, _ = self.store.get_or_create(incoming_sid)
        scope.setdefault("state", {})["session_id"] = sid

        async def send_with_cookie(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                cookie = (
                    f"{self.cookie_name}={sid}; Max-Age={self.ttl_seconds}; Path=/; "
                    "HttpOnly; Secure; SameSite=Lax"
                )
                headers.append((b"set-cookie", cookie.encode("ascii")))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_cookie)
