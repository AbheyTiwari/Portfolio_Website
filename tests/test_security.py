import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import main


class FakeModels:
    def __init__(self):
        self.calls = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(text="Safe reply")


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    main.sessions.clear()
    main.notification_counts.clear()
    main.notification_day = main.date.today()
    main.gemini_day = main.date.today()
    main.gemini_calls = 0
    fake = FakeModels()
    monkeypatch.setattr(main, "client", SimpleNamespace(models=fake))
    try:
        main.limiter._storage.reset()
    except Exception:
        pass
    yield fake
    main.sessions.clear()


@pytest.fixture
def clients():
    with TestClient(main.app, base_url="https://testserver") as first, TestClient(
        main.app, base_url="https://testserver"
    ) as second:
        yield first, second


def test_static_isolation(clients):
    first, _ = clients
    for path in ("/main.py", "/requirements.txt", "/.git/config", "/.env", "/agnets/full-stack-product-engineer-SKILL.md"):
        assert first.get(path).status_code == 404
    assert first.get("/Abhey_Tiwari_CV%205.pdf").status_code == 200


def test_sessions_do_not_share_history(clients, reset_state):
    first, second = clients
    first.post("/chat", json={"message": "first client"})
    first.post("/chat", json={"message": "second message"})
    second.post("/chat", json={"message": "other client"})
    assert len(reset_state.calls[-2]["contents"]) == 3
    assert len(reset_state.calls[-1]["contents"]) == 1
    assert first.cookies.get(main.SESSION_COOKIE) != second.cookies.get(main.SESSION_COOKIE)


def test_session_ttl_expiry(clients):
    first, _ = clients
    first.get("/")
    sid = first.cookies[main.SESSION_COOKIE]
    main.sessions[sid]["history"].append("private")
    main.sessions[sid]["last_seen"] = time.monotonic() - main.SESSION_TTL_SECONDS - 1
    first.get("/")
    assert sid not in main.sessions
    assert first.cookies[main.SESSION_COOKIE] != sid


def test_rate_limit_returns_friendly_429(clients):
    first, _ = clients
    statuses = [first.post("/chat", json={"message": "hello"}).status_code for _ in range(11)]
    assert statuses[-1] == 429
    assert "message" in first.post("/chat", json={"message": "still limited"}).json()


def test_daily_gemini_cap_returns_friendly_429(clients, monkeypatch):
    first, _ = clients
    monkeypatch.setattr(main, "DAILY_GEMINI_LIMIT", 1)
    assert first.post("/chat", json={"message": "first"}).status_code == 200
    response = first.post("/chat", json={"message": "over cap"})
    assert response.status_code == 429
    assert "tomorrow" in response.json()["message"]


@pytest.mark.parametrize("message", ["", "   ", "x" * 501, "bad\ninput"])
def test_invalid_messages_return_422(clients, message):
    first, _ = clients
    assert first.post("/chat", json={"message": message}).status_code == 422


def test_extra_fields_return_422(clients):
    first, _ = clients
    assert first.post("/chat", json={"message": "hello", "extra": True}).status_code == 422


def test_email_html_is_escaped(monkeypatch):
    sent = {}
    monkeypatch.setattr(main, "RESEND_API_KEY", "configured")
    monkeypatch.setattr(main.resend.Emails, "send", lambda payload: sent.update(payload) or {"id": "test"})
    main.send_notification('<img src=x onerror="alert(1)">', '<script>alert(1)</script>')
    assert "&lt;img" in sent["html"]
    assert "&lt;script&gt;" in sent["html"]
    assert "<img src=x" not in sent["html"]


def test_no_cors_and_security_headers(clients):
    first, _ = clients
    response = first.get("/")
    assert "access-control-allow-origin" not in response.headers
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert "unsafe-eval" not in response.headers["content-security-policy"]
    assert response.headers["strict-transport-security"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "camera=()" in response.headers["permissions-policy"]


def test_health_is_minimal(clients):
    first, _ = clients
    assert first.get("/health").json() == {"status": "ok"}


def test_reset_only_affects_callers_session(clients):
    first, second = clients
    first.post("/chat", json={"message": "one"})
    second.post("/chat", json={"message": "two"})
    one = first.cookies[main.SESSION_COOKIE]
    two = second.cookies[main.SESSION_COOKIE]
    first.delete("/chat/reset")
    assert main.sessions[one]["history"] == []
    assert len(main.sessions[two]["history"]) == 2
