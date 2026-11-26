"""The homelab launcher page (deploy/launcher, ADR-040) must stay a plain page."""

from __future__ import annotations

import re
from pathlib import Path

PAGE = Path(__file__).resolve().parents[1] / "deploy" / "launcher" / "index.html"


def test_launcher_can_never_claim_other_apps_links() -> None:
    html = PAGE.read_text(encoding="utf-8")
    # A manifest or service worker on "/" would make Android route every app on the host here.
    assert not re.search(r'<link[^>]+rel="manifest"', html)
    assert "serviceWorker" not in html


def test_launcher_lists_every_app() -> None:
    html = PAGE.read_text(encoding="utf-8")
    hrefs = re.findall(r'<a class="app" href="([^"]+)"', html)
    assert hrefs == [
        "/docs/",
        "/studio/",
        "/listener/",
        "https://gpu-desktop.example.ts.net:10011/clips/",
        "https://gpu-desktop.example.ts.net:10012/nightshift/",
        "https://gpu-desktop.example.ts.net:10020/",
    ]
