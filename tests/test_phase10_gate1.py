import os, tempfile
os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")
os.environ["DATABASE_PATH"] = tempfile.mktemp(suffix=".db")
os.environ.pop("DATABASE_URL", None)
from fastapi.testclient import TestClient
import app as appmod

client = TestClient(appmod.app)

def test_policy_pages_three_languages_and_seo():
    for slug in ("privacy", "terms", "contact"):
        for lang, direction in (("ar", "rtl"), ("en", "ltr"), ("zh", "ltr")):
            r = client.get(f"/{slug}?lang={lang}")
            assert r.status_code == 200 and f'dir="{direction}"' in r.text
    assert "Disallow: /admin" in client.get("/robots.txt").text
    assert "/privacy" in client.get("/sitemap.xml").text
    home = client.get("/").text
    assert "/privacy" in home and "/terms" in home and "/company/register" in home

def test_private_consultation_not_stored_or_shared():
    appmod.init_db()
    with appmod.db() as conn:
        before = conn.execute("SELECT COUNT(*) AS c FROM leads").fetchone()["c"]
    r = client.post("/api/consultation", json={"message": "النت يفصل عندنا كل شوي، وش الحل؟", "language": "ar"})
    assert r.status_code == 200
    body = r.json()
    assert body["private"] is True and body["stored"] is False
    assert body["shared_with_companies"] is False and body["answer"]
    assert "source" in body and "is_ai" in body
    with appmod.db() as conn:
        after = conn.execute("SELECT COUNT(*) AS c FROM leads").fetchone()["c"]
    assert after == before

def test_session_secret_never_known_constant(monkeypatch):
    monkeypatch.delenv("SESSION_SECRET", raising=False)
    monkeypatch.setattr(appmod, "ADMIN_PASSWORD", "")
    import hashlib
    known = hashlib.sha256(b"saudi-business-ai-session:").digest()
    assert appmod._session_secret() != known
    assert len(appmod._session_secret()) >= 32

def test_cross_site_cookie_write_rejected_and_headers():
    client.post("/login", data={"email": os.environ["ADMIN_EMAIL"], "password": os.environ["ADMIN_PASSWORD"]})
    r = client.post("/api/admin/companies/1/status", json={"status": "active"},
                    headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    r = client.get("/")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert "camera=()" in r.headers["permissions-policy"]

def test_spoofed_forwarded_for_ignored_without_trusted_proxy(monkeypatch):
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("TRUST_PROXY", raising=False)
    class Req:
        headers = {"x-forwarded-for": "1.2.3.4"}
        client = type("C", (), {"host": "127.0.0.1"})()
    assert appmod.client_ip(Req()) == "127.0.0.1"
