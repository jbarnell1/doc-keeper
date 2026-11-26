"""Template rendering. ``page()`` is the single way routes render HTML, so every page gets the same
context: the mount prefix (``base``, ADR-002), navigation, and the static asset version."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from doc_keeper import clock, vocab

WEB_DIR = Path(__file__).resolve().parent
STATIC_DIR = WEB_DIR / "static"
templates = Jinja2Templates(directory=WEB_DIR / "templates")
templates.env.filters["friendly"] = clock.friendly


@dataclass(frozen=True)
class NavItem:
    key: str
    label: str
    path: str
    icon: str  # name of an inline SVG symbol in base.html


# Items appear as their phase ships; the bottom bar keeps a stable order.
NAV: tuple[NavItem, ...] = (
    NavItem("home", "Home", "/", "home"),
    NavItem("documents", "Documents", "/documents", "files"),
    NavItem("capture", "Capture", "/capture", "camera"),
    NavItem("things", "Things", "/things", "box"),
    NavItem("settings", "Settings", "/settings", "gear"),
)


def _asset_version() -> str:
    digest = hashlib.sha256()
    for path in sorted(STATIC_DIR.rglob("*")):
        if path.is_file():
            digest.update(f"{path.relative_to(STATIC_DIR)}:{path.stat().st_mtime_ns}".encode())
    return digest.hexdigest()[:10]


ASSET_VERSION = _asset_version()


def base_path(request: Request) -> str:
    return str(request.scope.get("root_path", "")).rstrip("/")


def page(request: Request, template: str, active: str = "", **ctx: Any) -> HTMLResponse:
    context = {
        "base": base_path(request),
        "nav": NAV,
        "active": active,
        "asset_v": ASSET_VERSION,
        "doc_types": vocab.DOC_TYPES,
        **ctx,
    }
    return templates.TemplateResponse(request, template, context)


def partial(request: Request, template: str, **ctx: Any) -> HTMLResponse:
    """Render a fragment (HTMX swap target) with the same base context."""
    return templates.TemplateResponse(
        request, template, {"base": base_path(request), "asset_v": ASSET_VERSION, **ctx}
    )
