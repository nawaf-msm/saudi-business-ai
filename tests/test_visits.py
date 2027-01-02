import os

os.environ["ADMIN_EMAIL"] = "a@b.sa"
os.environ["ADMIN_PASSWORD"] = "test-pass"

from fastapi.testclient import TestClient

import app as m

m.init_db()


def logged_in_client():
    c = TestClient(m.app)
    r = c.post("/login", data={"email": "a@b.sa", "password": "test-pass"},
               follow_redirects=False)
    assert r.status_code == 303
    return c


def test_stats_requires_auth():
    c = TestClient(m.app)
    assert c.get("/api/stats").status_code == 401


def test_homepage_visit_increments_counter():
    c = logged_in_client()
    before = c.get("/api/stats").json()["total_visits"]
    assert c.get("/").status_code == 200
    assert c.get("/").status_code == 200
    after = c.get("/api/stats").json()["total_visits"]
    assert after == before + 2


def test_dashboard_shows_visits_public_does_not():
    c = logged_in_client()
    dash = c.get("/dashboard")
    assert dash.status_code == 200
    assert 'id="visits"' in dash.text
    assert "/api/stats" in dash.text
    public = TestClient(m.app).get("/")
    assert public.status_code == 200
    assert 'id="visits"' not in public.text


def test_dashboard_stats_never_show_false_zero_while_loading():
    c = logged_in_client()
    dash = c.get("/dashboard").text
    # Placeholders are an em dash, not 0, so a slow/failed stats fetch
    # can never be read as "zero visitors / zero requests".
    for el in ("total", "high", "open", "visits"):
        assert f'id="{el}">—</strong>' in dash
        assert f'id="{el}">0</strong>' not in dash
    # loadStats retries before giving up.
    assert "for(let i=0;i<3;i++)" in dash
