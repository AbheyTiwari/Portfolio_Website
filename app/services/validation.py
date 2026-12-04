import json
import re
from urllib.parse import urlsplit


def plain_text(value: str, label: str, maximum: int, *, required: bool = False) -> str:
    value = value.strip()
    if required and not value:
        raise ValueError(f"{label} is required")
    if len(value) > maximum:
        raise ValueError(f"{label} is too long (maximum {maximum} characters)")
    if any(ord(char) < 32 and char not in "\n\t" for char in value):
        raise ValueError(f"{label} contains control characters")
    return value


def slug_value(value: str) -> str:
    value = plain_text(value, "Slug", 80, required=True)
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value):
        raise ValueError("Slug must use lowercase letters, numbers, and hyphens")
    return value


def https_url(value: str, label: str, *, required: bool = False, max_len: int = 500) -> str:
    value = plain_text(value, label, max_len, required=required)
    if not value:
        return ""
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or any(char.isspace() for char in value):
        raise ValueError(f"{label} must be an absolute HTTPS URL")
    return value


def tags_value(value: str, label: str = "Tags") -> list[str]:
    items = [part.strip() for part in value.split(",") if part.strip()]
    if len(items) > 8:
        raise ValueError(f"{label} allows at most 8 items")
    return [plain_text(item, label, 30, required=True) for item in items]


def contact_links_value(value: str) -> dict[str, str]:
    try:
        links = json.loads(value or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError("Contact links must be a JSON object") from exc
    if not isinstance(links, dict) or len(links) > 8:
        raise ValueError("Contact links must be an object with at most 8 entries")
    result = {}
    for label, value in links.items():
        safe_label = plain_text(str(label), "Link label", 30, required=True)
        if isinstance(value, str):
            url, display = value, ""
        elif isinstance(value, dict) and set(value).issubset({"url", "text"}) and "url" in value:
            url, display = value["url"], value.get("text", "")
            if not isinstance(url, str) or not isinstance(display, str):
                raise ValueError("Link URL and display text must be strings")
            display = plain_text(display, "Link display text", 120)
        else:
            raise ValueError("Each contact link must be a URL or an object with URL and text")
        safe_url = https_url(url, "Link URL", required=True)
        result[safe_label] = {"url": safe_url, "text": display} if display else safe_url
    return result
