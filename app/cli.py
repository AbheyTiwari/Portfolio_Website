import argparse
import re
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from bs4 import BeautifulSoup
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import create_database_engine
from app.models.content import Award, ExperienceEntry, MediaAsset, Project, SiteSettings, SkillGroup
from app.services.media import store_image

ROOT = Path(__file__).resolve().parents[1]


def _slug(value: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return value[:80] or "content"


def _text(node, separator=" "):
    return node.get_text(separator=separator, strip=True) if node else ""


def _image_stem(filename: str):
    return re.sub(r"-(?:480|800|1200|1344)$", "", Path(filename).stem)


def seed_content() -> int:
    settings = get_settings()
    engine = create_database_engine(settings)
    if engine is None:
        raise RuntimeError("DATABASE_URL must be set to seed content")
    source_path = ROOT / "app" / "fallback" / "index.html"
    soup = BeautifulSoup(source_path.read_text(encoding="utf-8"), "html.parser")
    with Session(engine) as db, db.begin():
        site = db.get(SiteSettings, 1)
        changed = site is None
        initial_settings = None if site is None else (
            site.name, site.title, site.tagline, site.meta_description, site.canonical_base_url,
            site.availability_text, site.contact_email, site.contact_phone, site.contact_links,
            site.resume_path, site.knowledge_extra, site.og_image_group_id, site.og_image_alt,
        )
        if site is None:
            site = SiteSettings(id=1)
            db.add(site)
            db.flush()
        if not site.name:
            site.name = _text(soup.select_one(".nav-logo")) or "Portfolio"
        if not site.title:
            site.title = _text(soup.select_one(".nav-tag")) or "Portfolio"
        if not site.tagline:
            site.tagline = _text(soup.select_one(".hero-desc"), separator=" ")
        if not site.meta_description:
            meta = soup.select_one('meta[name="description"]')
            site.meta_description = meta.get("content", "") if meta else ""
        if not site.canonical_base_url:
            canonical = soup.select_one('link[rel="canonical"]')
            candidate = canonical.get("href", "") if canonical else ""
            site.canonical_base_url = settings.public_base_url or f"{urlsplit(candidate).scheme}://{urlsplit(candidate).netloc}"
        if not site.availability_text:
            site.availability_text = _text(soup.select_one(".status-pill")).lstrip("● ")
        if not site.contact_email:
            node = soup.select_one('a[href^="mailto:"]')
            site.contact_email = _text(node.select_one(".contact-val")).removesuffix(" ↗") if node else ""
        if not site.contact_phone:
            node = soup.select_one('a[href^="tel:"]')
            site.contact_phone = _text(node.select_one(".contact-val")).removesuffix(" ↗") if node else ""
        if not site.contact_links:
            site.contact_links = {
                _text(link.select_one(".contact-label")): {
                    "url": link.get("href", ""),
                    "text": _text(link.select_one(".contact-val")).removesuffix(" ↗"),
                }
                for link in soup.select(".contact-links a")
                if link.get("href", "").startswith("https://")
            }
        if not site.resume_path:
            site.resume_path = "/abhey-tiwari-resume.pdf"
        knowledge_file = ROOT / "app" / "data" / "knowledge.md"
        if not site.knowledge_extra and knowledge_file.exists():
            site.knowledge_extra = knowledge_file.read_text(encoding="utf-8")[:10000]

        image_groups = {}
        media_empty = not db.scalar(select(MediaAsset.id).limit(1))
        for image_path in (sorted((ROOT / "public" / "images").glob("*")) if media_empty else []):
            if image_path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
                continue
            image_groups.setdefault(_image_stem(image_path.name), []).append(image_path)
        project_nodes = soup.select("#work .project-featured, #work .project-card")
        project_alt = {}
        for node in project_nodes:
            image = node.select_one("img")
            if image and image.get("src"):
                stem = _image_stem(Path(image["src"]).name)
                project_alt[stem] = image.get("alt", "")
        groups = {}
        for stem, paths in image_groups.items():
            paths.sort(key=lambda item: int(re.search(r"-(\d+)$", item.stem).group(1)) if re.search(r"-(\d+)$", item.stem) else 0, reverse=True)
            alt = project_alt.get(stem) or ("Portrait of " + site.name if stem.startswith("abhey-tiwari") else "Portfolio image: " + stem.replace("-", " "))
            groups[stem] = UUID(store_image(db, paths[0].read_bytes(), alt))
        og_path = ROOT / "public" / "og-image.jpg"
        if not site.og_image_group_id and og_path.exists():
            site.og_image_alt = site.og_image_alt or f"{site.name} portfolio preview"
            site.og_image_group_id = UUID(store_image(db, og_path.read_bytes(), site.og_image_alt, og_image=True))

        if not db.scalar(select(Project.id).limit(1)):
            changed = True
            for order, node in enumerate(project_nodes):
                title_node = node.select_one("h3")
                title = _text(title_node)
                if not title:
                    continue
                description = _text(node.select_one(".project-info p")) or _text(node.select_one(":scope > p"))
                url_node = node.select_one(".project-cta") or node.select_one(".project-img-link")
                image = node.select_one("img")
                stem = _image_stem(Path(image.get("src", "")).name) if image else ""
                db.add(Project(
                    slug=_slug(title), title=title, description=description,
                    image_label=_text(node.select_one(".project-img-label")),
                    image_placeholder=_text(node.select_one(".img-placeholder p")),
                    image_group_id=groups.get(stem), image_alt=image.get("alt", "") if image else "",
                    url=url_node.get("href", "") if url_node else "",
                    tags=[_text(tag) for tag in node.select(".project-tech span")],
                    published=True, sort_order=order,
                ))
        if not db.scalar(select(ExperienceEntry.id).limit(1)):
            changed = True
            for order, node in enumerate(soup.select("#experience .exp-item")):
                title = _text(node.select_one("h3"))
                if not title:
                    continue
                db.add(ExperienceEntry(
                    slug=_slug(title), title=title,
                    organization=_text(node.select_one(".exp-company")),
                    period=_text(node.select_one(".exp-date")),
                    description="\n".join(_text(li) for li in node.select(".exp-mid li")),
                    tags=[_text(tag) for tag in node.select(".exp-right span")],
                    published=True, sort_order=order,
                ))
        if not db.scalar(select(SkillGroup.id).limit(1)):
            changed = True
            for order, node in enumerate(soup.select("#skills .skill-col")):
                title = _text(node.select_one("h3"))
                db.add(SkillGroup(slug=_slug(title), title=title,
                                  skills=[_text(li) for li in node.select("li")],
                                  published=True, sort_order=order))
        if not db.scalar(select(Award.id).limit(1)):
            changed = True
            for order, node in enumerate(soup.select("#awards .exp-item")):
                title = _text(node.select_one("h3"))
                if not title:
                    continue
                db.add(Award(slug=_slug(title), title=title,
                             organization=_text(node.select_one(".exp-company")),
                             period=_text(node.select_one(".exp-date")),
                             description="\n".join(_text(li) for li in node.select(".exp-mid li")),
                             tags=[_text(tag) for tag in node.select(".exp-right span")],
                             published=True, sort_order=order))
        current_settings = (
            site.name, site.title, site.tagline, site.meta_description, site.canonical_base_url,
            site.availability_text, site.contact_email, site.contact_phone, site.contact_links,
            site.resume_path, site.knowledge_extra, site.og_image_group_id, site.og_image_alt,
        )
        if initial_settings is not None and current_settings != initial_settings:
            changed = True
        if changed:
            site.content_version += 1
    engine.dispose()
    return 0


def main():
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    parser.add_argument("command", choices=["seed-content"])
    args = parser.parse_args()
    if args.command == "seed-content":
        seed_content()
        print("Content seed completed.")


if __name__ == "__main__":
    main()
