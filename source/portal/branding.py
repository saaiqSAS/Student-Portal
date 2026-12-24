"""School branding and server settings stored beside the local database."""
import json
import re
from pathlib import Path

from django.conf import settings
from django.templatetags.static import static


DEFAULT_BRANDING = {
    "school_name": "Your School",
    "primary_color": "#9900CC",
    "port": 8765,
    "logo_mark": "",
    "logo_full": "",
}
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


def load_branding():
    path = Path(settings.DATA_DIR) / "portal_settings.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        raw = {}
    value = dict(DEFAULT_BRANDING)
    if isinstance(raw, dict):
        value.update({key: raw.get(key, default) for key, default in DEFAULT_BRANDING.items()})
    name = str(value.get("school_name", "Your School")).strip()[:100]
    color = str(value.get("primary_color", DEFAULT_BRANDING["primary_color"]))
    port = value.get("port", DEFAULT_BRANDING["port"])
    try:
        port = int(port)
    except (TypeError, ValueError):
        port = DEFAULT_BRANDING["port"]
    if not 1024 <= port <= 65535:
        port = DEFAULT_BRANDING["port"]
    return {
        "school_name": name or "Your School",
        "primary_color": color if COLOR_RE.fullmatch(color) else DEFAULT_BRANDING["primary_color"],
        "port": port,
        "logo_mark": _valid_logo(value.get("logo_mark")),
        "logo_full": _valid_logo(value.get("logo_full")),
    }


def _valid_logo(filename):
    filename = str(filename or "")
    if Path(filename).name != filename or Path(filename).suffix.lower() not in IMAGE_EXTENSIONS:
        return ""
    path = Path(settings.DATA_DIR) / "branding" / filename
    return filename if path.is_file() else ""


def brand_context(request):
    branding = load_branding()
    initials = "".join(part[0] for part in branding["school_name"].split()[:2]).upper() or "S"
    branding["initials"] = initials
    branding["logo_mark_url"] = "/brand/mark/" if branding["logo_mark"] else ""
    branding["logo_full_url"] = "/brand/full/" if branding["logo_full"] else ""
    branding["default_logo_url"] = static("portal/icon-512.png")
    branding["favicon_url"] = branding["logo_mark_url"] or static("portal/icon-32.png")
    branding["favicon_ico_url"] = "" if branding["logo_mark_url"] else static("portal/favicon.ico")
    branding["apple_touch_icon_url"] = branding["logo_mark_url"] or static("portal/icon-512.png")
    branding["dark_color"] = "color-mix(in srgb, %s 78%%, black)" % branding["primary_color"]
    return {"portal_brand": branding}
