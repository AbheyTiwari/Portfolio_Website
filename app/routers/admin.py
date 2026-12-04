import hmac
import logging
import secrets
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.content import AdminAuditLog, Award, ExperienceEntry, MediaAsset, Project, SiteSettings, SkillGroup
from app.services.media import MAX_TOTAL_BYTES, store_image
from app.services.validation import contact_links_value, https_url, plain_text, slug_value, tags_value

logger = logging.getLogger("app.admin")
router = APIRouter(prefix="/admin", include_in_schema=False)

CONTENT = {
    "projects": (Project, "Projects", "#work"),
    "experience": (ExperienceEntry, "Experience", "#experience"),
    "skills": (SkillGroup, "Skills", "#skills"),
    "awards": (Award, "Awards", "#awards"),
}
MAX_LENGTHS = {
    "slug": 80, "title": 160, "organization": 160, "period": 120,
    "description": 8000, "url": 500, "image_alt": 240, "image_label": 240, "image_placeholder": 240,
}


def _serializer(request: Request):
    secret = request.app.state.settings.admin_session_secret
    if not secret or not secret.get_secret_value():
        return None
    return URLSafeTimedSerializer(secret.get_secret_value(), salt="portfolio-cms-admin")


def _secure_cookie(request: Request) -> bool:
    return request.app.state.settings.env == "production"


def _cookie(response, request: Request, name: str, token: str, max_age: int):
    response.set_cookie(name, token, max_age=max_age, httponly=True, secure=_secure_cookie(request), samesite="strict", path="/admin")


def _load_cookie(request: Request, name: str, max_age: int):
    serializer = _serializer(request)
    if not serializer:
        return None
    try:
        return serializer.loads(request.cookies.get(name, ""), max_age=max_age)
    except (BadSignature, SignatureExpired):
        return None


def _admin_payload(request: Request):
    payload = _load_cookie(request, "cms_admin", 8 * 60 * 60)
    username = request.app.state.settings.admin_username
    if not payload or not username or payload.get("user") != username or not payload.get("csrf"):
        return None
    return payload


def _login_page(request: Request, error: str = ""):
    serializer = _serializer(request)
    if not serializer:
        return HTMLResponse("Admin access is not configured.", status_code=503)
    csrf = secrets.token_urlsafe(24)
    response = request.app.state.templates.TemplateResponse(
        request=request,
        name="admin_login.html",
        context={"csrf": csrf, "error": error},
    )
    _cookie(response, request, "cms_preauth", serializer.dumps({"csrf": csrf}), 600)
    return response


async def _form_with_csrf(request: Request, payload: dict | None):
    form = await request.form()
    if payload:
        expected = payload.get("csrf", "")
    else:
        preauth = _load_cookie(request, "cms_preauth", 600)
        expected = preauth.get("csrf", "") if preauth else ""
    supplied = str(form.get("csrf_token", ""))
    if not expected or not hmac.compare_digest(expected, supplied):
        return form, False
    return form, True


def _settings(db: Session) -> SiteSettings:
    row = db.get(SiteSettings, 1)
    if row is None:
        row = SiteSettings(id=1)
        db.add(row)
        db.flush()
    return row


def _bump(db: Session):
    settings = _settings(db)
    settings.content_version += 1


def _audit(db: Session, request: Request, action: str, entity_type: str, entity_id: str = ""):
    db.add(AdminAuditLog(
        actor=request.app.state.settings.admin_username or "admin",
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id),
    ))


def _editor_values(item, kind):
    result = {key: getattr(item, key, "") for key in MAX_LENGTHS}
    result["tags"] = ", ".join(getattr(item, "tags", []) or [])
    result["skills"] = ", ".join(getattr(item, "skills", []) or [])
    result["published"] = getattr(item, "published", False)
    result["image_group_id"] = str(getattr(item, "image_group_id", "") or "")
    return result


def _apply_content_values(item, kind: str, form, db: Session):
    item.slug = slug_value(str(form.get("slug", "")))
    for field in ("title", "organization", "period", "description", "image_label", "image_placeholder"):
        if hasattr(item, field):
            item_value = plain_text(str(form.get(field, "")), field.title(), MAX_LENGTHS[field], required=field in {"title"})
            setattr(item, field, item_value)
    if hasattr(item, "url"):
        item.url = https_url(str(form.get("url", "")), "Project URL")
    if hasattr(item, "tags"):
        item.tags = tags_value(str(form.get("tags", "")))
    if hasattr(item, "skills"):
        item.skills = tags_value(str(form.get("skills", "")), "Skills")
    if hasattr(item, "published"):
        item.published = str(form.get("published", "")) in {"1", "on", "true"}
    if hasattr(item, "image_alt"):
        item.image_alt = plain_text(str(form.get("image_alt", "")), "Image alt text", 240)
        group_value = str(form.get("image_group_id", "")).strip()
        item.image_group_id = UUID(group_value) if group_value else None
        upload = form.get("image")
        if upload is not None and getattr(upload, "filename", ""):
            if not item.image_alt:
                raise ValueError("Alt text is required for every uploaded image")
            image_data = upload.file.read(8 * 1024 * 1024 + 1)
            item.image_group_id = UUID(store_image(db, image_data, item.image_alt))
        if item.image_group_id and not item.image_alt:
            raise ValueError("Alt text is required when an image is set")
    item.sort_order = int(form.get("sort_order", getattr(item, "sort_order", 0)) or 0)


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return _login_page(request)


@router.post("/login", response_class=HTMLResponse)
async def login(request: Request):
    form, valid_csrf = await _form_with_csrf(request, None)
    if not valid_csrf:
        return _login_page(request, "Your login form expired. Please try again.")
    settings = request.app.state.settings
    serializer = _serializer(request)
    supplied_user = str(form.get("username", ""))
    supplied_password = str(form.get("password", ""))
    expected_password = settings.admin_password.get_secret_value() if settings.admin_password else ""
    valid = bool(settings.admin_username and expected_password)
    valid &= hmac.compare_digest(supplied_user, settings.admin_username or "")
    valid &= hmac.compare_digest(supplied_password, expected_password)
    if not valid or not serializer:
        return _login_page(request, "Sign-in failed.")
    csrf = secrets.token_urlsafe(24)
    response = RedirectResponse("/admin/", status_code=303)
    _cookie(response, request, "cms_admin", serializer.dumps({"user": settings.admin_username, "csrf": csrf}), 8 * 60 * 60)
    response.delete_cookie("cms_preauth", path="/admin")
    return response


@router.get("/logout")
def logout_get(request: Request):
    if not _admin_payload(request):
        return RedirectResponse("/admin/login", status_code=303)
    return RedirectResponse("/admin/", status_code=303)


@router.post("/logout")
async def logout(request: Request):
    payload = _admin_payload(request)
    if not payload:
        return RedirectResponse("/admin/login", status_code=303)
    _, valid = await _form_with_csrf(request, payload)
    if not valid:
        return HTMLResponse("CSRF validation failed", status_code=403)
    response = RedirectResponse("/admin/login", status_code=303)
    response.delete_cookie("cms_admin", path="/admin")
    return response


@router.get("/")
def dashboard(request: Request):
    payload = _admin_payload(request)
    if not payload:
        return RedirectResponse("/admin/login", status_code=303)
    engine = request.app.state.db_engine
    if engine is None:
        return HTMLResponse("Database is not configured.", status_code=503)
    with Session(engine) as db:
        usage = db.scalar(select(func.coalesce(func.sum(func.length(MediaAsset.data)), 0))) or 0
        settings = _settings(db)
        counts = {key: db.scalar(select(func.count()).select_from(model)) or 0 for key, (model, _, _) in CONTENT.items()}
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="admin_home.html",
        context={"csrf": payload["csrf"], "usage": usage, "max_usage": MAX_TOTAL_BYTES, "counts": counts, "settings": settings},
    )


@router.get("/settings")
def settings_page(request: Request):
    payload = _admin_payload(request)
    if not payload:
        return RedirectResponse("/admin/login", status_code=303)
    engine = request.app.state.db_engine
    if engine is None:
        return HTMLResponse("Database is not configured.", status_code=503)
    with Session(engine) as db:
        settings = _settings(db)
        values = {key: getattr(settings, key) for key in (
            "name", "title", "tagline", "meta_description", "canonical_base_url", "availability_text",
            "contact_email", "contact_phone", "contact_links", "resume_path", "knowledge_extra",
            "og_image_group_id", "og_image_alt",
        )}
        db.expunge(settings)
    return request.app.state.templates.TemplateResponse(request=request, name="admin_settings.html", context={"csrf": payload["csrf"], "settings": values, "error": ""})


@router.post("/settings")
async def save_settings(request: Request):
    payload = _admin_payload(request)
    if not payload:
        return RedirectResponse("/admin/login", status_code=303)
    form, valid = await _form_with_csrf(request, payload)
    if not valid:
        return HTMLResponse("CSRF validation failed", status_code=403)
    engine = request.app.state.db_engine
    if engine is None:
        return HTMLResponse("Database is not configured.", status_code=503)
    try:
        with Session(engine) as db, db.begin():
            settings = _settings(db)
            settings.name = plain_text(str(form.get("name", "")), "Name", 120, required=True)
            settings.title = plain_text(str(form.get("title", "")), "Title", 160, required=True)
            settings.tagline = plain_text(str(form.get("tagline", "")), "Tagline", 240)
            settings.meta_description = plain_text(str(form.get("meta_description", "")), "Meta description", 320)
            settings.canonical_base_url = https_url(str(form.get("canonical_base_url", "")), "Canonical base URL", required=True)
            settings.availability_text = plain_text(str(form.get("availability_text", "")), "Availability", 240)
            settings.contact_email = plain_text(str(form.get("contact_email", "")), "Contact email", 254)
            settings.contact_phone = plain_text(str(form.get("contact_phone", "")), "Contact phone", 40)
            settings.contact_links = contact_links_value(str(form.get("contact_links", "{}")))
            resume = plain_text(str(form.get("resume_path", "")), "Resume path", 300)
            if resume and (not resume.startswith("/") or resume.startswith("//") or ".." in resume.split("/")):
                raise ValueError("Resume path must be a same-site absolute path")
            settings.resume_path = resume
            settings.knowledge_extra = plain_text(str(form.get("knowledge_extra", "")), "AI knowledge", 10000)
            settings.og_image_alt = plain_text(str(form.get("og_image_alt", "")), "OG image alt text", 240)
            upload = form.get("og_image")
            if upload is not None and getattr(upload, "filename", ""):
                if not settings.og_image_alt:
                    raise ValueError("Alt text is required for the OG image")
                image_data = upload.file.read(8 * 1024 * 1024 + 1)
                settings.og_image_group_id = UUID(store_image(db, image_data, settings.og_image_alt, og_image=True))
            if settings.og_image_group_id and not settings.og_image_alt:
                raise ValueError("Alt text is required when an OG image is set")
            settings.content_version += 1
            _audit(db, request, "update", "site_settings", "1")
            db.flush()
            values = {key: getattr(settings, key) for key in (
                "name", "title", "tagline", "meta_description", "canonical_base_url", "availability_text",
                "contact_email", "contact_phone", "contact_links", "resume_path", "knowledge_extra",
            )}
        return RedirectResponse("/admin/settings", status_code=303)
    except (ValueError, IntegrityError) as exc:
        values = {key: str(form.get(key, "")) for key in (
            "name", "title", "tagline", "meta_description", "canonical_base_url", "availability_text",
            "contact_email", "contact_phone", "resume_path", "knowledge_extra", "og_image_alt",
        )}
        values["contact_links"] = str(form.get("contact_links", "{}"))
        return request.app.state.templates.TemplateResponse(request=request, name="admin_settings.html", context={"csrf": payload["csrf"], "settings": values, "error": str(exc)}, status_code=400)


@router.get("/{kind}")
def content_list(kind: str, request: Request):
    payload = _admin_payload(request)
    if not payload:
        return RedirectResponse("/admin/login", status_code=303)
    spec = CONTENT.get(kind)
    if not spec or request.app.state.db_engine is None:
        return HTMLResponse("Not found", status_code=404)
    model, label, site_anchor = spec
    with Session(request.app.state.db_engine) as db:
        items = db.scalars(select(model).order_by(model.sort_order, model.updated_at)).all()
        for item in items:
            db.expunge(item)
    return request.app.state.templates.TemplateResponse(request=request, name="admin_list.html", context={"csrf": payload["csrf"], "kind": kind, "label": label, "items": items, "site_anchor": site_anchor})


@router.get("/{kind}/new")
def new_content(kind: str, request: Request):
    return _edit_page(kind, None, request)


@router.post("/{kind}")
async def create_content(kind: str, request: Request):
    return await _save_content(kind, None, request)


@router.get("/{kind}/{item_id}")
def edit_content(kind: str, item_id: str, request: Request):
    return _edit_page(kind, item_id, request)


@router.post("/{kind}/{item_id}")
async def update_content(kind: str, item_id: str, request: Request):
    return await _save_content(kind, item_id, request)


def _edit_page(kind, item_id, request):
    payload = _admin_payload(request)
    if not payload:
        return RedirectResponse("/admin/login", status_code=303)
    spec = CONTENT.get(kind)
    if not spec or request.app.state.db_engine is None:
        return HTMLResponse("Not found", status_code=404)
    model, label, site_anchor = spec
    with Session(request.app.state.db_engine) as db:
        item = db.get(model, UUID(item_id)) if item_id else model()
        if item is None:
            return HTMLResponse("Not found", status_code=404)
        values = _editor_values(item, kind)
        db.expunge(item)
    return request.app.state.templates.TemplateResponse(request=request, name="admin_edit.html", context={"csrf": payload["csrf"], "kind": kind, "label": label, "item_id": item_id or "", "values": values, "error": ""})


async def _save_content(kind, item_id, request):
    payload = _admin_payload(request)
    if not payload:
        return RedirectResponse("/admin/login", status_code=303)
    form, valid = await _form_with_csrf(request, payload)
    if not valid:
        return HTMLResponse("CSRF validation failed", status_code=403)
    spec = CONTENT.get(kind)
    engine = request.app.state.db_engine
    if not spec or engine is None:
        return HTMLResponse("Not found", status_code=404)
    model, label, _ = spec
    try:
        with Session(engine) as db, db.begin():
            item = db.get(model, UUID(item_id)) if item_id else model()
            if item is None:
                return HTMLResponse("Not found", status_code=404)
            _apply_content_values(item, kind, form, db)
            duplicate = db.scalar(select(model.id).where(model.slug == item.slug, model.id != item.id))
            if duplicate:
                raise ValueError("That slug is already in use")
            if not item_id:
                db.add(item)
            _bump(db)
            db.flush()
            _audit(db, request, "create" if not item_id else "update", kind, item.id)
        return RedirectResponse(f"/admin/{kind}", status_code=303)
    except (ValueError, IntegrityError, SQLAlchemyError) as exc:
        values = dict(form)
        for key in ("image", "csrf_token"):
            values.pop(key, None)
        return request.app.state.templates.TemplateResponse(request=request, name="admin_edit.html", context={"csrf": payload["csrf"], "kind": kind, "label": label, "item_id": item_id or "", "values": values, "error": str(exc)}, status_code=400)


@router.post("/{kind}/{item_id}/delete")
async def delete_content(kind: str, item_id: str, request: Request):
    return await _mutate_content(kind, item_id, request, "delete")


@router.post("/{kind}/{item_id}/publish")
async def toggle_publish(kind: str, item_id: str, request: Request):
    return await _mutate_content(kind, item_id, request, "publish")


@router.post("/{kind}/{item_id}/move/{direction}")
async def move_content(kind: str, item_id: str, direction: str, request: Request):
    return await _mutate_content(kind, item_id, request, "move", direction)


async def _mutate_content(kind, item_id, request, action, direction=""):
    payload = _admin_payload(request)
    if not payload:
        return RedirectResponse("/admin/login", status_code=303)
    form, valid = await _form_with_csrf(request, payload)
    if not valid:
        return HTMLResponse("CSRF validation failed", status_code=403)
    spec = CONTENT.get(kind)
    engine = request.app.state.db_engine
    if not spec or engine is None or (action == "move" and direction not in {"up", "down"}):
        return HTMLResponse("Not found", status_code=404)
    model, _, _ = spec
    try:
        with Session(engine) as db, db.begin():
            item = db.get(model, UUID(item_id))
            if item is None:
                return HTMLResponse("Not found", status_code=404)
            if action == "delete":
                db.delete(item)
                audit_action = "delete"
            elif action == "publish":
                item.published = not item.published
                audit_action = "publish" if item.published else "unpublish"
            else:
                items = db.scalars(select(model).order_by(model.sort_order, model.updated_at)).all()
                position = items.index(item)
                other_pos = position + (-1 if direction == "up" else 1)
                if 0 <= other_pos < len(items):
                    other = items[other_pos]
                    item.sort_order, other.sort_order = other.sort_order, item.sort_order
                audit_action = "reorder"
            _bump(db)
            _audit(db, request, audit_action, kind, item_id)
        return RedirectResponse(f"/admin/{kind}", status_code=303)
    except SQLAlchemyError:
        logger.exception("admin_content_mutation_failed", extra={"event": "admin_content_mutation_failed"})
        return HTMLResponse("Could not save that change.", status_code=500)
