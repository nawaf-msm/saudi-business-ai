"""Premium Dark UI/UX: design system, navigation, direction, roles."""
import os
import sys
import tempfile

os.environ.setdefault("DATABASE_PATH", tempfile.mktemp(suffix=".db"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402
import app as m  # noqa: E402
from ui_design import DESIGN_CSS, DESIGN_JS, inject_design  # noqa: E402

client = TestClient(m.app)


def test_design_tokens_and_motion():
    for token in ("#090F1E", "#111827", "#151F32", "#2563EB", "#60A5FA",
                  "--pd-success", "--pd-error", "--pd-warning",
                  "IBM Plex Sans Arabic", "prefers-reduced-motion",
                  ".pd-sidebar", ".pd-skeleton", ".pd-modal", ".pd-toast",
                  "@media(max-width:820px)", "@media(max-width:480px)"):
        assert token in DESIGN_CSS, token


def test_homepage_premium_sections_and_nav():
    html = client.get("/").text
    for marker in ("pd-design-system", "pd-design-js", "pd-nav",
                   "pd-home-sections", "specialties", "how", "request",
                   "/consultation", "/company/register", "pd-footer",
                   "data-pd-role=\"public\""):
        assert marker in html, marker
    # no admin link for the public, no invented statistics
    assert "/admin/dashboard" not in DESIGN_JS.split("role==='platform_admin'")[0].split("roleLinks")[0]
    assert "consent" in html.lower() or "موافقة" in html


def test_languages_and_direction_markers():
    for lang, direction in (("ar", "rtl"), ("en", "ltr"), ("zh", "ltr")):
        html = client.get(f"/consultation?lang={lang}").text
        assert "pd-design-system" in html
        assert f'dir="{direction}"' in html
    for word in ("كيف تعمل المنصة", "How It Works", "平台如何运作"):
        assert word in DESIGN_JS


def test_public_pages_get_design_and_forms_intact():
    for path in ("/login", "/company/register", "/company/login",
                 "/customer/register", "/customer/login", "/privacy",
                 "/terms", "/contact"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert "pd-design-system" in r.text, path
    # functional form fields unchanged
    reg = client.get("/company/register").text
    for field in ('name="email"', 'name="password"', 'name="specialties"',
                  'name="cities"'):
        assert field in reg
    home = client.get("/").text
    for field in ('id="leadForm"', 'name="consent_given"', 'name="city"',
                  'name="request_type"'):
        assert field in home


def test_role_aware_navigation_no_admin_for_public():
    html = inject_design("<html><head></head><body>x</body></html>", "public")
    assert 'data-pd-role="public"' in html
    admin = inject_design("<html><head></head><body>x</body></html>",
                          "platform_admin")
    assert 'data-pd-role="platform_admin"' in admin
    # idempotent injection
    assert inject_design(html, "public") == html


def test_status_icons_not_colour_only():
    for marker in ("pd-status-urgent", "pd-status-accepted",
                   "pd-status-rejected", "pd-status-completed",
                   "pd-status-expired", "pd-status-suspended"):
        assert marker in DESIGN_CSS and marker in DESIGN_JS


def test_api_untouched_by_design_injection():
    r = client.get("/api/health")
    assert r.status_code == 200
    assert "pd-design-system" not in r.text
