"""Adapted design patterns: no React/heavy dependency, accessible motion."""
import os
import sys
import tempfile

os.environ.setdefault("DATABASE_PATH", tempfile.mktemp(suffix=".db"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402
import app as m  # noqa: E402
from ui_design import DESIGN_CSS, DESIGN_JS  # noqa: E402

client = TestClient(m.app)


def test_shared_easing_and_component_patterns():
    for marker in (
        "--pd-ease:cubic-bezier(.22,1,.36,1)",
        "--pd-ease-out:cubic-bezier(.16,1,.3,1)",
        ".pd-scroll-progress", ".pd-progress", ".pd-copy-btn",
        ".pd-number", ".pd-reveal.pd-inview", ".pd-skip",
        "details.pd-faq[open]",
    ):
        assert marker in DESIGN_CSS, marker
    for marker in (
        "enhancePatterns", "data-progress", "progressbar",
        "navigator.clipboard.writeText", "IntersectionObserver",
        "prefers-reduced-motion: reduce", "toLocaleString",
        "aria-label", "pdToast",
    ):
        assert marker in DESIGN_JS, marker


def test_svg_icons_replace_emoji_and_random_glyphs():
    assert "var ICONS=" in DESIGN_JS
    assert "<svg viewBox=" in DESIGN_JS
    for glyph in ("🔒", "🏢", "⚙", "⏸", "✦", "◆", "☰", "▦", "▤"):
        assert glyph not in DESIGN_JS, glyph
    # Decorative liquid-glass / drag patterns are not introduced.
    assert "liquid" not in DESIGN_CSS.lower()
    assert "draggable" not in DESIGN_JS


def test_prices_and_homepage_functions_unchanged():
    html = client.get("/").text
    for price in ("149", "349", "799"):
        assert price in html
    for field in ('id="leadForm"', 'name="consent_given"',
                  'name="city"', 'name="request_type"'):
        assert field in html
    assert "pd-design-system" in html and "pd-design-js" in html
