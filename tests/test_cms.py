import io
import hashlib
import struct
import zlib
from uuid import uuid4
from uuid import UUID

import piexif
import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.db.base import Base
from app.main import create_app
from app.models.content import AdminAuditLog, Award, ExperienceEntry, MediaAsset, Project, SiteSettings, SkillGroup
from app.services.media import store_image


def make_cms(*, analytics=False):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    event.listen(engine, "connect", lambda connection, _record: connection.create_function("char_length", 1, len))
    Base.metadata.create_all(engine)
    settings = Settings(
        _env_file=None,
        env="test",
        admin_username="cms-admin",
        admin_password="local-test-password-not-real",
        admin_session_secret="local-test-session-secret-that-is-long-enough",
        public_base_url="https://portfolio.example.test",
        analytics_script_url="https://analytics.example.test/script.js" if analytics else None,
        analytics_website_id="test-site" if analytics else None,
        analytics_api_origin="https://analytics.example.test" if analytics else None,
    )
    app = create_app(settings, ai_service=object(), db_engine=engine)
    return app, engine


def seed_rows(engine):
    with Session(engine) as db, db.begin():
        db.add(SiteSettings(
            id=1, name="Test Owner", title="Test Engineer", tagline="Builds useful systems",
            meta_description="A test portfolio", canonical_base_url="https://portfolio.example.test",
            availability_text="Available for work", contact_email="owner@example.test",
            contact_phone="+10000000000", contact_links={"GitHub": "https://github.com/example"},
            resume_path="/resume.pdf", knowledge_extra="Education: Test University",
        ))
        db.add(Project(slug="published-project", title="Published Project", description="Visible text", tags=["FastAPI"], published=True, sort_order=0))
        db.add(Project(slug="draft-project", title="Draft Project", description="Secret draft", tags=["Hidden"], published=False, sort_order=1))
        db.add(ExperienceEntry(slug="test-experience", title="Test Experience", organization="Example Org", period="2024", description="Did useful work", tags=["Python"], published=True, sort_order=0))
        db.add(SkillGroup(slug="test-skills", title="Testing Skills", skills=["Python", "HTML"], published=True, sort_order=0))
        db.add(Award(slug="test-award", title="Test Award", organization="Example School", period="2025", description="Won an award", tags=["Research"], published=True, sort_order=0))


def admin_client(app):
    client = TestClient(app, base_url="https://testserver")
    page = client.get("/admin/login")
    csrf = BeautifulSoup(page.text, "html.parser").select_one('[name="csrf_token"]')["value"]
    response = client.post("/admin/login", data={"csrf_token": csrf, "username": "cms-admin", "password": "local-test-password-not-real"})
    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    csrf = soup.select_one('[name="csrf_token"]')["value"]
    return client, csrf


@pytest.fixture
def cms():
    app, engine = make_cms()
    seed_rows(engine)
    with TestClient(app, base_url="https://testserver") as client:
        yield app, engine, client
    engine.dispose()


def test_public_page_is_server_rendered_escaped_and_cached(cms):
    app, engine, client = cms
    with Session(engine) as db, db.begin():
        item = db.get(Project, db.scalar(select(Project.id).where(Project.slug == "published-project")))
        item.title = "<script>alert(1)</script>"
        db.get(SiteSettings, 1).content_version += 1
    response = client.get("/")
    assert response.status_code == 200
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text
    assert "<script>alert(1)</script>" not in response.text
    assert "Test Experience" in response.text and "Testing Skills" in response.text
    assert "Draft Project" not in response.text and "Secret draft" not in response.text
    assert response.headers["etag"]
    assert client.get("/", headers={"If-None-Match": response.headers["etag"]}).status_code == 304
    with Session(engine) as db, db.begin():
        db.get(Project, db.scalar(select(Project.id).where(Project.slug == "published-project"))).title = "Updated Project"
        db.get(SiteSettings, 1).content_version += 1
    updated = client.get("/")
    assert "Updated Project" in updated.text
    assert updated.headers["etag"] != response.headers["etag"]
    prompt = app.state.content_service.prompt()
    assert "Updated Project" in prompt and "Test Experience" in prompt and "Education: Test University" in prompt
    assert "Draft Project" not in prompt and "Secret draft" not in prompt


def test_home_fallback_and_index_redirect(cms):
    _, _, client = cms
    response = client.get("/index.html", follow_redirects=False)
    assert response.status_code == 301 and response.headers["location"] == "/"


def test_last_good_render_is_served_when_database_fails(cms):
    app, _, client = cms
    first = client.get("/")
    class BrokenEngine:
        def connect(self):
            raise OSError("database unavailable")
    app.state.content_service.engine = BrokenEngine()
    after_failure = client.get("/")
    assert after_failure.status_code == 200
    assert "Published Project" in after_failure.text
    assert after_failure.headers["etag"] == first.headers["etag"]


def test_sitemap_and_robots_are_dynamic(cms):
    _, _, client = cms
    sitemap = client.get("/sitemap.xml")
    assert sitemap.status_code == 200
    assert "https://portfolio.example.test/" in sitemap.text
    assert "draft-project" not in sitemap.text
    robots = client.get("/robots.txt")
    assert "Disallow: /admin/" in robots.text
    assert "Sitemap: https://portfolio.example.test/sitemap.xml" in robots.text


def test_admin_auth_csrf_and_create_edit_delete_post(cms):
    app, engine, _ = cms
    anonymous = TestClient(app, base_url="https://testserver")
    assert anonymous.get("/admin/projects", follow_redirects=False).status_code == 303
    client, csrf = admin_client(app)
    assert client.get("/admin/").status_code == 200
    assert client.post("/admin/projects", data={"title": "No token"}).status_code == 403
    response = client.post("/admin/projects", follow_redirects=False, data={
        "csrf_token": csrf, "slug": "admin-added", "title": "<script>alert(1)</script>",
        "description": "Safe plain text", "url": "https://example.test/project",
        "tags": "FastAPI, Testing", "published": "1", "sort_order": "4",
    })
    assert response.status_code == 303
    with Session(engine) as db:
        created = db.scalar(select(Project).where(Project.slug == "admin-added"))
        assert created is not None and created.published is True
        assert db.get(SiteSettings, 1).content_version > 1
        event = db.scalar(select(AdminAuditLog).where(AdminAuditLog.entity_id == str(created.id)))
        assert event is not None and event.action == "create" and event.entity_type == "projects"
        assert event.actor == "cms-admin"
    page = client.get("/admin/projects")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text
    assert "<script>alert(1)</script>" not in page.text
    delete = client.post(f"/admin/projects/{created.id}/delete", follow_redirects=False, data={"csrf_token": csrf})
    assert delete.status_code == 303
    with Session(engine) as db:
        assert db.get(Project, created.id) is None


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,evil", "/relative/path", "https://user:pass@example.test"])
def test_project_urls_reject_non_public_safe_values(cms, url):
    app, engine, _ = cms
    client, csrf = admin_client(app)
    response = client.post("/admin/projects", data={
        "csrf_token": csrf, "slug": "bad-url", "title": "Bad URL", "url": url,
        "description": "Plain text", "tags": "safe",
    })
    assert response.status_code == 400
    with Session(engine) as db:
        assert db.scalar(select(Project.id).where(Project.slug == "bad-url")) is None


def _png(width=900, height=600):
    image = Image.new("RGB", (width, height), "#336699")
    stream = io.BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


def _pixel_bomb_png():
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data) & 0xFFFFFFFF)
    header = struct.pack(">IIBBBBB", 10001, 5000, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IEND", b"")


@pytest.mark.parametrize("image_data,filename", [
    (b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", "attack.svg"),
    (b"not an image", "wrong.png"),
    (b"x" * (8 * 1024 * 1024 + 1), "too-large.png"),
    (_pixel_bomb_png(), "pixel-bomb.png"),
])
def test_upload_rejects_svg_wrong_bytes_oversize_and_pixel_bomb(cms, image_data, filename):
    app, engine, _ = cms
    client, csrf = admin_client(app)
    response = client.post("/admin/projects", data={
        "csrf_token": csrf, "slug": "upload-test", "title": "Upload Test", "image_alt": "Test image",
    }, files={"image": (filename, image_data)})
    assert response.status_code == 400
    with Session(engine) as db:
        assert db.scalar(select(Project.id).where(Project.slug == "upload-test")) is None
        assert not db.scalars(select(MediaAsset)).first()


def test_image_variants_strip_exif_and_media_headers(cms):
    _, engine, client = cms
    source = Image.new("RGB", (900, 600), "red")
    exif = piexif.dump({"0th": {}, "Exif": {}, "GPS": {
        piexif.GPSIFD.GPSLatitudeRef: "N",
        piexif.GPSIFD.GPSLatitude: ((37, 1), (48, 1), (0, 1)),
    }, "1st": {}, "thumbnail": None})
    stream = io.BytesIO()
    source.save(stream, "JPEG", exif=exif)
    with Session(engine) as db, db.begin():
        group = store_image(db, stream.getvalue(), "A red test image")
    with Session(engine) as db:
        rows = db.scalars(select(MediaAsset).where(MediaAsset.group_id == UUID(group)).order_by(MediaAsset.width)).all()
        assert [row.width for row in rows] == [480, 800]
        image = Image.open(io.BytesIO(rows[0].data))
        assert not image.getexif().get_ifd(34853)
        digest = rows[0].sha256
    response = client.get(f"/media/{digest}.webp")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert response.headers["etag"] == f'"{digest}"'
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-type"] == "image/webp"


def test_security_headers_and_analytics_origin(cms):
    app, engine = make_cms(analytics=True)
    seed_rows(engine)
    client = TestClient(app, base_url="https://testserver")
    response = client.get("/")
    csp = response.headers["content-security-policy"]
    assert "script-src 'self' 'nonce-" in csp
    assert "https://analytics.example.test" in csp
    assert "https://analytics.example.test" in csp.split("connect-src", 1)[1]
    assert "unsafe-eval" not in csp
    assert "cdnjs.cloudflare.com" not in csp
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "frame-ancestors 'none'" in csp
    nonce = BeautifulSoup(response.text, "html.parser").select_one('script[type="application/ld+json"]')["nonce"]
    assert f"'nonce-{nonce}'" in csp
    assert 'data-website-id="test-site"' in response.text
    engine.dispose()


def test_no_cors_and_admin_routes_are_protected(cms):
    app, _, client = cms
    page = client.get("/")
    assert "access-control-allow-origin" not in page.headers
    anonymous = TestClient(app, base_url="https://testserver")
    authenticated, csrf = admin_client(app)
    for route in app.routes:
        if not getattr(route, "path", "").startswith("/admin"):
            continue
        if route.path in {"/admin/login"}:
            continue
        path = route.path.replace("{kind}", "projects").replace("{item_id}", str(uuid4())).replace("{direction}", "up")
        for method in route.methods.intersection({"GET", "POST"}):
            if method == "GET":
                response = anonymous.get(path, follow_redirects=False)
                assert response.status_code == 303, (path, method, response.status_code)
            else:
                response = anonymous.post(path, follow_redirects=False)
                assert response.status_code == 303, (path, method, response.status_code)
                response = authenticated.post(path, data={"invalid": "no csrf"}, follow_redirects=False)
                assert response.status_code == 403, (path, method, response.status_code)


def test_db_down_serves_fallback_200():
    class BrokenEngine:
        def connect(self):
            raise OSError("database unavailable")
        def dispose(self):
            pass
    app = create_app(Settings(_env_file=None, env="test"), ai_service=object(), db_engine=BrokenEngine())
    with TestClient(app, base_url="https://testserver") as client:
        response = client.get("/")
    assert response.status_code == 200
    assert "<!DOCTYPE html>" in response.text or "<!doctype html>" in response.text.lower()


def test_seed_cli_is_idempotent(tmp_path, monkeypatch):
    from app import cli
    path = tmp_path / "cms-seed.sqlite"
    engine = create_engine(f"sqlite:///{path}")
    event.listen(engine, "connect", lambda connection, _record: connection.create_function("char_length", 1, len))
    Base.metadata.create_all(engine)
    monkeypatch.setattr(cli, "get_settings", lambda: Settings(_env_file=None, env="test", database_url=f"sqlite:///{path}"))
    monkeypatch.setattr(cli, "create_database_engine", lambda _settings: create_engine(f"sqlite:///{path}"))
    cli.seed_content()
    with Session(engine) as db:
        counts = tuple(db.scalar(select(func.count()).select_from(model)) for model in (Project, ExperienceEntry, SkillGroup, Award, MediaAsset))
        version = db.get(SiteSettings, 1).content_version
        assert all(count > 0 for count in counts)
    cli.seed_content()
    with Session(engine) as db:
        counts_after = tuple(db.scalar(select(func.count()).select_from(model)) for model in (Project, ExperienceEntry, SkillGroup, Award, MediaAsset))
        assert counts_after == counts
        assert db.get(SiteSettings, 1).content_version == version
    app = create_app(Settings(_env_file=None, env="test"), ai_service=object(), db_engine=engine)
    with TestClient(app, base_url="https://testserver") as client:
        rendered_html = client.get("/").text
    original_html = (cli.ROOT / "app" / "fallback" / "index.html").read_text(encoding="utf-8")
    original_soup = BeautifulSoup(original_html, "html.parser")
    rendered_soup = BeautifulSoup(rendered_html, "html.parser")
    for soup in (original_soup, rendered_soup):
        for node in soup(["script", "style", "noscript"]):
            node.decompose()
    original_text = " ".join(original_soup.body.get_text(" ", strip=True).split())
    rendered_text = " ".join(rendered_soup.body.get_text(" ", strip=True).split())
    original_classes = {value for node in original_soup.select("[class]") for value in node.get("class", [])}
    rendered_classes = {value for node in rendered_soup.select("[class]") for value in node.get("class", [])}
    assert rendered_classes == original_classes
    assert {node.get("style") for node in rendered_soup.select("[style]")} == {node.get("style") for node in original_soup.select("[style]")}
    selectors = ["nav", ".nav-mobile", "#home", ".marquee-strip", "#work", "#skills", "#experience", "#awards", "#contact", "#contact .section-label", "#contact .contact-title", "#contact .contact-links", "#contact .contact-form", "#contact .status-pill", ".footer", ".ai-fab", "#aiModal"]
    mismatched = []
    for selector in selectors:
        old = original_soup.select_one(selector)
        new = rendered_soup.select_one(selector)
        old_text = " ".join(old.get_text(" ", strip=True).split()) if old else ""
        new_text = " ".join(new.get_text(" ", strip=True).split()) if new else ""
        if old_text != new_text:
            mismatched.append(selector)
    assert not mismatched, "visible text differs in: " + ", ".join(mismatched)
    assert hashlib.sha256(rendered_text.encode()).digest() == hashlib.sha256(original_text.encode()).digest()
    engine.dispose()


def test_og_upload_is_exact_size_and_requires_alt_text():
    source = Image.new("RGB", (1400, 900), "blue")
    stream = io.BytesIO()
    source.save(stream, "PNG")
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    event.listen(engine, "connect", lambda connection, _record: connection.create_function("char_length", 1, len))
    Base.metadata.create_all(engine)
    with Session(engine) as db, db.begin():
        group = store_image(db, stream.getvalue(), "OG preview image", og_image=True)
    with Session(engine) as db:
        asset = db.scalar(select(MediaAsset).where(MediaAsset.group_id == UUID(group)))
        assert asset.width == 1200 and asset.height == 630
    with Session(engine) as db, db.begin():
        with pytest.raises(ValueError, match="Alt text is required"):
            store_image(db, stream.getvalue(), "", og_image=True)
    engine.dispose()
