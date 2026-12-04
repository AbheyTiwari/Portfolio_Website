import hashlib
import logging
from datetime import timezone
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.content import Award, ExperienceEntry, MediaAsset, Project, SiteSettings, SkillGroup

logger = logging.getLogger("app.content")
ROOT = Path(__file__).resolve().parents[2]
_templates = Environment(
    loader=FileSystemLoader(ROOT / "app" / "templates"),
    autoescape=select_autoescape(["html", "xml"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


def _canonical(settings: SiteSettings | None, config: Settings) -> str:
    return (settings.canonical_base_url if settings else "") or config.public_base_url or "https://example.invalid"


def _iso(value):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


class ContentService:
    """Bounded in-process render and prompt caches keyed by the settings version."""

    def __init__(self, engine, settings: Settings):
        self.engine = engine
        self.settings = settings
        self._version = None
        self._home: str | None = None
        self._etag: str | None = None
        self._prompt: str | None = None

    def _load(self):
        if self.engine is None:
            return None
        with self.engine.connect() as connection:
            if connection.dialect.name == "postgresql":
                connection.execute(text("SET LOCAL statement_timeout = '3000ms'"))
            with Session(bind=connection) as db:
                settings = db.get(SiteSettings, 1)
                if settings is None:
                    return None
                version = settings.content_version
                if version == self._version and self._home is not None:
                    return settings, version, None
                projects = db.scalars(select(Project).where(Project.published.is_(True)).order_by(Project.sort_order, Project.updated_at)).all()
                experience = db.scalars(select(ExperienceEntry).where(ExperienceEntry.published.is_(True)).order_by(ExperienceEntry.sort_order, ExperienceEntry.updated_at)).all()
                skills = db.scalars(select(SkillGroup).where(SkillGroup.published.is_(True)).order_by(SkillGroup.sort_order, SkillGroup.updated_at)).all()
                awards = db.scalars(select(Award).where(Award.published.is_(True)).order_by(Award.sort_order, Award.updated_at)).all()
                media_rows = db.scalars(select(MediaAsset)).all()
                return settings, version, (projects, experience, skills, awards, media_rows)

    def home(self, if_none_match: str | None = None, csp_nonce: str = ""):
        try:
            loaded = self._load()
            if loaded is None:
                return self._fallback(csp_nonce), None, False
            settings, version, collections = loaded
            if collections is None:
                html = self._home
                etag = self._etag
            else:
                projects, experience, skills, awards, media_rows = collections
                if not any((projects, experience, skills, awards)):
                    return self._fallback(csp_nonce), None, False
                base = _canonical(settings, self.settings).rstrip("/")
                og_sha = next((row.sha256 for row in media_rows if row.group_id == settings.og_image_group_id and row.width == 1200), None)
                context = {
                    "settings": settings,
                    "projects": projects,
                    "experience": experience,
                    "skills": skills,
                    "awards": awards,
                    "base_url": base,
                    "og_image_url": f"{base}/media/{og_sha}.webp" if og_sha else f"{base}/og-image.jpg",
                    "media": self._media_map(media_rows),
                    "analytics_script_url": self.settings.analytics_script_url,
                    "analytics_website_id": self.settings.analytics_website_id,
                    "analytics_api_origin": self.settings.analytics_api_origin,
                    "canonical_url": f"{base}/",
                    "csp_nonce": "__CSP_NONCE__",
                    "jsonld": {
                        "@context": "https://schema.org",
                        "@type": "Person",
                        "name": settings.name,
                        "url": f"{base}/",
                        "jobTitle": settings.title,
                        "description": settings.meta_description,
                        "image": f"{base}/images/abhey-tiwari-1344.webp",
                        "sameAs": [value.get("url", "") if isinstance(value, dict) else value for value in (settings.contact_links or {}).values()],
                    },
                }
                html = _templates.get_template("index.html").render(**context)
                etag = '"' + hashlib.sha256(html.encode("utf-8")).hexdigest() + '"'
                self._home, self._etag, self._version = html, etag, version
                self._prompt = self._build_prompt(settings, projects, experience, skills, awards)
            if if_none_match and if_none_match.strip() == etag:
                return "", etag, True
            return html.replace("__CSP_NONCE__", csp_nonce), etag, False
        except (SQLAlchemyError, OSError, ValueError):
            logger.warning("content_render_unavailable", extra={"event": "content_render_unavailable"})
            if self._home is not None:
                if if_none_match and if_none_match.strip() == self._etag:
                    return "", self._etag, True
                return self._home.replace("__CSP_NONCE__", csp_nonce), self._etag, False
            return self._fallback(csp_nonce), None, False

    @staticmethod
    def _media_map(rows):
        grouped = {}
        for row in rows:
            grouped.setdefault(str(row.group_id), {})[row.width] = row
        return grouped

    @staticmethod
    def _build_prompt(settings, projects, experience, skills, awards):
        published = []
        for label, entries in (("Projects", projects), ("Experience", experience), ("Skills", skills), ("Awards", awards)):
            for item in entries:
                values = [getattr(item, field, "") for field in ("title", "organization", "period", "description")]
                values += getattr(item, "tags", []) or getattr(item, "skills", [])
                published.append(label + ": " + " | ".join(str(v) for v in values if v))
        published.append("Availability: " + settings.availability_text)
        if settings.contact_email:
            published.append("Contact email: " + settings.contact_email)
        if settings.contact_phone:
            published.append("Contact phone: " + settings.contact_phone)
        for label, value in (settings.contact_links or {}).items():
            url = value.get("url", "") if isinstance(value, dict) else value
            if url:
                published.append(f"Contact {label}: {url}")
        if settings.knowledge_extra:
            published.append(settings.knowledge_extra)
        return "You are the AI assistant on a portfolio website. Answer only from this published portfolio information.\n\n" + "\n".join(published)

    def prompt(self):
        try:
            loaded = self._load()
            if loaded and loaded[2] is not None:
                settings, version, (projects, experience, skills, awards, _media) = loaded
                self._prompt = self._build_prompt(settings, projects, experience, skills, awards)
                self._version = version
                return self._prompt
            if loaded and self._prompt is not None:
                return self._prompt
        except SQLAlchemyError:
            logger.warning("content_prompt_unavailable", extra={"event": "content_prompt_unavailable"})
        return ""

    def sitemap(self):
        base = (self.settings.public_base_url or "https://example.invalid").rstrip("/")
        latest = None
        if self.engine is not None:
            try:
                with Session(self.engine) as db:
                    settings = db.get(SiteSettings, 1)
                    base = _canonical(settings, self.settings).rstrip("/")
                    for model in (Project, ExperienceEntry, SkillGroup, Award):
                        rows = db.scalars(select(model).where(model.published.is_(True)).order_by(model.updated_at.desc())).all()
                        changed = max((row.updated_at for row in rows if row.updated_at), default=None)
                        if changed and (latest is None or changed > latest):
                            latest = changed
                    xml = _templates.get_template("sitemap.xml").render(entries=[(base + "/", latest)], iso=_iso)
                    return xml
            except SQLAlchemyError:
                pass
        return _templates.get_template("sitemap.xml").render(entries=[(base + "/", latest)], iso=_iso)

    def robots(self):
        base = (self.settings.public_base_url or "https://example.invalid").rstrip("/")
        if self.engine is not None:
            try:
                with Session(self.engine) as db:
                    base = _canonical(db.get(SiteSettings, 1), self.settings).rstrip("/")
            except SQLAlchemyError:
                logger.warning("robots_settings_unavailable", extra={"event": "robots_settings_unavailable"})
        return f"User-agent: *\nAllow: /\nDisallow: /admin/\nSitemap: {base}/sitemap.xml\n"

    @staticmethod
    def _fallback(csp_nonce: str = ""):
        path = ROOT / "app" / "fallback" / "index.html"
        try:
            html = path.read_text(encoding="utf-8")
            return html.replace('<script type="application/ld+json">', f'<script type="application/ld+json" nonce="{csp_nonce}">')
        except OSError:
            return "<!doctype html><title>Portfolio temporarily unavailable</title>"
