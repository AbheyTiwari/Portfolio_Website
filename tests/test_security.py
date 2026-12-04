import logging
import os
import time
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from fastapi import Request
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, inspect
from starlette.routing import Route

from app.core.config import Settings
from app.main import create_app
from app.services.ai import AIService
from app.services.email import send_notification
from app.services.sessions import SessionStore
from app.routers.chat import SESSION_COOKIE


class FakeAI:
    configured = True

    def __init__(self, replies=None):
        self.calls = []
        self.replies = list(replies or ["Safe reply"])

    async def reply(self, history):
        self.calls.append(list(history))
        return self.replies.pop(0) if self.replies else "Safe reply"


class FakeBrokenEngine:
    def connect(self):
        raise OSError("database connection includes details")

    def dispose(self):
        pass


def make_app(*, daily_limit=500, fake_ai=None, engine=None, notification_sender=None):
    settings = Settings(_env_file=None, env="test", daily_gemini_limit=daily_limit)
    return create_app(
        settings,
        ai_service=fake_ai or FakeAI(),
        session_store=SessionStore(),
        db_engine=engine,
        notification_sender=notification_sender or (lambda *_args: None),
    )


@pytest.fixture
def reset_state():
    fake = FakeAI()
    store = SessionStore()
    app = create_app(
        Settings(_env_file=None, env="test"),
        ai_service=fake,
        session_store=store,
        db_engine=None,
        notification_sender=lambda *_args: None,
    )
    return SimpleNamespace(app=app, ai=fake, store=store)


@pytest.fixture
def clients(reset_state):
    with TestClient(reset_state.app, base_url="https://testserver") as first, TestClient(
        reset_state.app, base_url="https://testserver"
    ) as second:
        yield first, second


def test_static_isolation(clients):
    first, _ = clients
    for path in (
        "/main.py",
        "/requirements.txt",
        "/.git/config",
        "/.env",
        "/app/main.py",
        "/.github/workflows/security.yml",
        "/agnets/full-stack-product-engineer-SKILL.md",
        "/agnetsfull-stack-product-engineer-SKILL.md",
    ):
        assert first.get(path).status_code == 404
    assert first.get("/abhey-tiwari-resume.pdf").status_code == 200


def test_legacy_resume_paths_permanently_redirect(clients):
    first, _ = clients
    for path in (
        "/Abhey_Tiwari_CV%205.pdf",
        "/Abhey_Tiwari_CV 5.pdf",
        "/Abhey_Tiwari_CV_5.pdf",
    ):
        response = first.get(path, follow_redirects=False)
        assert response.status_code == 301
        assert response.headers["location"] == "/abhey-tiwari-resume.pdf"


def test_privacy_page_is_existing_static_content(clients):
    first, _ = clients
    response = first.get("/privacy/")
    assert response.status_code == 200
    assert "PRIVACY POLICY" in response.text


def test_sessions_do_not_share_history(clients, reset_state):
    first, second = clients
    first.post("/chat", json={"message": "first client"})
    first.post("/chat", json={"message": "second message"})
    second.post("/chat", json={"message": "other client"})
    assert len(reset_state.ai.calls[-2]) == 3
    assert len(reset_state.ai.calls[-1]) == 1
    assert first.cookies.get(SESSION_COOKIE) != second.cookies.get(SESSION_COOKIE)


def test_session_ttl_expiry(clients, reset_state):
    first, _ = clients
    first.get("/")
    sid = first.cookies[SESSION_COOKIE]
    reset_state.store.sessions[sid].history.append({"role": "user", "text": "private"})
    reset_state.store.sessions[sid].last_seen = time.monotonic() - reset_state.store.ttl_seconds - 1
    first.get("/")
    assert sid not in reset_state.store.sessions
    assert first.cookies[SESSION_COOKIE] != sid


def test_rate_limit_returns_friendly_429(clients):
    first, _ = clients
    statuses = [first.post("/chat", json={"message": "hello"}).status_code for _ in range(11)]
    assert statuses[-1] == 429
    assert "message" in first.post("/chat", json={"message": "still limited"}).json()


def test_daily_gemini_cap_returns_friendly_429():
    app = make_app(daily_limit=1)
    with TestClient(app, base_url="https://testserver") as client:
        assert client.post("/chat", json={"message": "first"}).status_code == 200
        response = client.post("/chat", json={"message": "over cap"})
    assert response.status_code == 429
    assert "tomorrow" in response.json()["message"]


@pytest.mark.parametrize("message", ["", "   ", "x" * 501, "bad\ninput", "\nleading control"])
def test_invalid_messages_return_422(clients, message):
    first, _ = clients
    assert first.post("/chat", json={"message": message}).status_code == 422


def test_extra_fields_return_422(clients):
    first, _ = clients
    assert first.post("/chat", json={"message": "hello", "extra": True}).status_code == 422


def test_email_html_is_escaped(monkeypatch):
    sent = {}
    monkeypatch.setattr("app.services.email.resend.Emails.send", lambda payload: sent.update(payload) or {"id": "test"})
    settings = Settings(
        _env_file=None,
        env="test",
        resend_api_key=SecretStr("configured-test-value"),
        notify_email="notify@example.com",
    )
    send_notification('<img src=x onerror="alert(1)">', "<script>alert(1)</script>", settings)
    assert "&lt;img" in sent["html"]
    assert "&lt;script&gt;" in sent["html"]
    assert "<img src=x" not in sent["html"]
    assert "\r" not in sent["subject"] and "\n" not in sent["subject"]


def test_no_cors_and_security_headers(clients):
    first, _ = clients
    response = first.get("/")
    assert "access-control-allow-origin" not in response.headers
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert "unsafe-eval" not in response.headers["content-security-policy"]
    assert "unsafe-inline" not in response.headers["content-security-policy"].split("script-src", 1)[1].split(";", 1)[0]
    assert response.headers["strict-transport-security"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "camera=()" in response.headers["permissions-policy"]


def test_health_is_minimal(clients):
    first, _ = clients
    assert first.get("/health").json() == {"status": "ok"}
    assert first.get("/livez").json() == {"status": "ok"}


def test_readyz_is_generic_when_database_is_unavailable():
    app = make_app(engine=FakeBrokenEngine())
    with TestClient(app, base_url="https://testserver") as client:
        response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded"}
    assert "database connection includes details" not in response.text


def test_reset_only_affects_callers_session(clients, reset_state):
    first, second = clients
    first.post("/chat", json={"message": "one"})
    second.post("/chat", json={"message": "two"})
    one = first.cookies[SESSION_COOKIE]
    two = second.cookies[SESSION_COOKIE]
    first.delete("/chat/reset")
    assert reset_state.store.sessions[one].history == []
    assert len(reset_state.store.sessions[two].history) == 2


def test_production_settings_fail_without_database_and_hash_secret(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DB_URL", raising=False)
    monkeypatch.delenv("IP_HASH_SECRET", raising=False)
    with pytest.raises(ValidationError, match="DATABASE_URL, IP_HASH_SECRET"):
        Settings(_env_file=None, env="production")


def test_database_url_normalization_preserves_ssl_options():
    settings = Settings(
        _env_file=None,
        env="test",
        database_url="postgresql://db.example.test/portfolio?sslmode=require",
    )
    assert settings.database_url.startswith("postgresql+psycopg://")
    assert settings.database_url.endswith("sslmode=require")


def test_ai_prompt_uses_curated_education_availability_and_projects():
    settings = Settings(_env_file=None, env="test")
    service = AIService(settings, client=object())
    assert "─── EDUCATION" in service.system_prompt
    assert "─── AVAILABILITY" in service.system_prompt
    assert "─── PROJECTS" in service.system_prompt


def test_session_store_enforces_history_and_session_bounds():
    store = SessionStore(ttl_seconds=1800, max_sessions=2, max_messages=20)
    oldest, _ = store.get_or_create(None, now=0)
    store.get_or_create(None, now=1)
    store.get_or_create(None, now=2)
    assert oldest not in store.sessions
    sid, _ = store.get_or_create(None, now=3)
    for number in range(22):
        store.append(sid, "user", str(number))
    assert len(store.history_snapshot(sid)) == 20


def test_notification_limits_are_per_session_and_per_day():
    store = SessionStore()
    session_ids = [store.get_or_create(None)[0] for _ in range(6)]
    assert store.claim_notification(session_ids[0]) is True
    assert store.claim_notification(session_ids[0]) is False
    for sid in session_ids[1:5]:
        assert store.claim_notification(sid) is True
    assert store.claim_notification(session_ids[5]) is False


def test_request_id_is_echoed_and_generic_errors_hide_tracebacks(reset_state):
    async def explode(_request: Request):
        raise RuntimeError("private body and stack marker")

    route = Route("/_explode", endpoint=explode, methods=["GET"])
    reset_state.app.router.routes.insert(-1, route)
    with TestClient(reset_state.app, base_url="https://testserver") as client:
        response = client.get("/_explode", headers={"X-Request-ID": "a4cc9d14-4834-4d5d-8425-0872126b4d75"})
    assert response.status_code == 500
    assert response.headers["x-request-id"] == "a4cc9d14-4834-4d5d-8425-0872126b4d75"
    assert "private body and stack marker" not in response.text
    assert "Traceback" not in response.text


def test_request_id_is_generated_when_missing(clients):
    first, _ = clients
    response = first.get("/health")
    assert len(response.headers["x-request-id"]) == 32


def test_chat_text_and_email_do_not_appear_in_logs(monkeypatch, caplog):
    user_text = "user_message_unique_marker"
    model_text = "model_reply_unique_marker [CONTACT_INTENT]"
    app = make_app(fake_ai=FakeAI([model_text]))
    caplog.set_level(logging.INFO)
    with TestClient(app, base_url="https://testserver") as client:
        response = client.post("/chat", json={"message": user_text})
    assert response.status_code == 200
    assert user_text not in caplog.text
    assert model_text not in caplog.text
    assert "@example.com" not in caplog.text


def test_alembic_upgrade_downgrade_upgrade_on_postgres():
    database_url = os.environ.get("DATABASE_URL")
    if not database_url or not database_url.startswith("postgresql"):
        pytest.skip("PostgreSQL DATABASE_URL is supplied in CI")
    config = Config("alembic.ini")
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    engine = create_engine(database_url)
    try:
        assert {
            "leads", "email_logs", "site_settings", "projects", "experience_entries",
            "skill_groups", "awards", "media_assets", "alembic_version",
            "admin_audit_logs",
        }.issubset(set(inspect(engine).get_table_names()))
    finally:
        engine.dispose()
    command.downgrade(config, "base")
    command.upgrade(config, "head")
