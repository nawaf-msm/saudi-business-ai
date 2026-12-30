import io, json, os, tempfile
os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")
os.environ["DATABASE_PATH"] = tempfile.mktemp(suffix=".db")
os.environ.pop("DATABASE_URL", None)
from fastapi.testclient import TestClient
import pytest
import ai_service, app as appmod, tenancy

client = TestClient(appmod.app)

@pytest.fixture(autouse=True)
def isolated_db(tmp_path):
    original=appmod.DB_PATH
    appmod.DB_PATH=tmp_path/"homepage-flows.db"
    appmod._RATE_BUCKETS.clear()
    appmod.init_db()
    yield
    appmod.DB_PATH=original

def admin_client():
    c = TestClient(appmod.app)
    r = c.post("/login", data={"email": os.environ["ADMIN_EMAIL"],
                               "password": os.environ["ADMIN_PASSWORD"]})
    assert r.status_code in (200, 303)
    return c

def test_homepage_internal_flows_and_truthful_sections():
    html = client.get("/").text
    assert 'href="/consultation"' in html
    assert 'href="#leadForm"' in html and 'id="leadForm"' in html
    assert "أطلب%20استشارة" not in html and "أطلب%20حل" not in html
    # WhatsApp/email only for complaints/suggestions.
    assert html.count("wa.me") == 2
    assert "عندي%20اقتراح" in html and "عندي%20شكوى" in html
    assert "mailto:nawafmsm18@gmail.com?subject=شكوى" in html
    assert "الواتساب والإيميل للشكاوى والاقتراحات فقط" in html
    for name in ("AI Assistant", "Automation Studio", "Business Intelligence",
                 "Document Intelligence", "Developer Portal", "Client Portal"):
        assert name in html
    assert "متاح الآن: استشارة خاصة داخل الموقع" in html
    assert "متاح الآن: حساب عميل ومتابعة الطلبات" in html
    assert html.count("قيد التطوير — غير متاح حالياً") >= 4
    assert "استشارات ذكية" in html and "بموافقة العميل" in html

def test_groq_consultation_reliable_not_stored(monkeypatch):
    settings = ai_service.AISettings(
        provider="external", external_enabled=True,
        external_allow_customer_data=True,
        external_url="https://api.groq.com/openai/v1/chat/completions",
        external_model="test-model", external_api_key="test-only",
        external_daily_limit=0)
    seen = {}
    def opener(request, timeout=None):
        seen["url"] = request.full_url
        body = {"choices": [{"message": {"content": json.dumps({
            "answer": "ابدأ بفحص الراوتر والكيبل ثم مزود الخدمة.",
            "reliable": True, "needs_followup": False, "reason": ""},
            ensure_ascii=False)}}]}
        return io.BytesIO(json.dumps(body).encode())
    result = ai_service.answer_consultation(
        "النت يفصل، وش أفحص؟", language="ar", settings=settings, opener=opener)
    assert seen["url"].startswith("https://api.groq.com/")
    assert result["source"] == "groq" and result["is_ai"] is True
    assert result["reliable"] is True and result["needs_followup"] is False
    # API path with reliable model: no follow-up, no lead.
    monkeypatch.setattr(appmod, "answer_consultation", lambda *a, **k: result)
    appmod.init_db()
    with appmod.db() as conn:
        appmod._init_consultation_followups(conn)
        before = conn.execute("SELECT COUNT(*) AS c FROM consultation_followups").fetchone()["c"]
        leads = conn.execute("SELECT COUNT(*) AS c FROM leads").fetchone()["c"]
    r = client.post("/api/consultation", json={"message": "سؤال عام", "language": "ar"})
    assert r.status_code == 200 and r.json()["stored"] is False
    assert r.json()["followup_id"] is None
    with appmod.db() as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM consultation_followups").fetchone()["c"] == before
        assert conn.execute("SELECT COUNT(*) AS c FROM leads").fetchone()["c"] == leads

def test_unreliable_consultation_followup_email_and_admin_only(monkeypatch):
    sent = {}
    class FakeSMTP:
        def __init__(self, host, port, timeout=None): sent["host"] = host
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def starttls(self): sent["tls"] = True
        def login(self, u, p): sent["login"] = u
        def send_message(self, msg): sent["msg"] = msg
    monkeypatch.setenv("SMTP_HOST", "smtp.example.sa")
    monkeypatch.setenv("SMTP_FROM", "platform@example.sa")
    monkeypatch.setenv("ADMIN_NOTIFICATION_EMAIL", "admin@example.sa")
    monkeypatch.setattr(appmod.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(appmod, "answer_consultation", lambda *a, **k: {
        "answer": "لا أستطيع الجزم دون فحص الموقع.", "reliable": False,
        "needs_followup": True, "reason": "needs_site_visit",
        "source": "groq", "model": "m", "is_ai": True, "fallback_reason": None})
    appmod.init_db()
    with appmod.db() as conn:
        leads = conn.execute("SELECT COUNT(*) AS c FROM leads").fetchone()["c"]
    r = client.post("/api/consultation", json={
        "message": "عطل معقد يحتاج فحصاً", "language": "ar",
        "contact_email": "visitor@example.sa"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["followup_id"] and body["followup_status"] == "new"
    assert body["admin_email_status"] == "sent"
    assert sent["msg"]["To"] == "admin@example.sa"
    assert "must not be shared with companies" in sent["msg"].get_content()
    with appmod.db() as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM leads").fetchone()["c"] == leads
    assert client.get("/api/admin/consultation-followups").status_code == 401
    admin = admin_client()
    rows = admin.get("/api/admin/consultation-followups").json()["followups"]
    row = [x for x in rows if x["id"] == body["followup_id"]][0]
    assert row["status"] == "new" and row["email_status"] == "sent"
    r = admin.patch(f"/api/admin/consultation-followups/{body['followup_id']}",
                    json={"status": "in_progress"})
    assert r.status_code == 200 and r.json()["status"] == "in_progress"
    assert "متابعة الاستشارات الخاصة" in admin.get("/admin/dashboard").text

def test_fallback_consultation_labelled_and_email_not_claimed(monkeypatch):
    monkeypatch.delenv("SMTP_HOST", raising=False)
    monkeypatch.delenv("SMTP_FROM", raising=False)
    result = ai_service.answer_consultation(
        "سؤال", language="ar", settings=ai_service.AISettings(provider="fallback"))
    assert result["source"] == "fallback_keyword" and result["is_ai"] is False
    assert result["needs_followup"] is True
    status, _ = appmod._send_admin_followup_email(1, "سؤال", "ai_unavailable")
    assert status == "not_configured"

def test_technical_solution_internal_form_consent_distribution():
    appmod.init_db()
    with appmod.db() as conn:
        tenancy.init_tenancy(conn)
        cid = tenancy.create_company(
            conn, "شركة حلول اختبار", status="active",
            subscription_status="trial", subscription_expires_at="2099-01-01")
        tenancy.set_company_specialties(conn, cid, ["telecom-networks"])
        tenancy.set_company_cities(conn, cid, ["riyadh"])
    payload = {"name": "زائر", "phone": "0501234567",
               "service": "حل تقني لشبكة", "details": "النت يفصل في المكتب",
               "city": "riyadh", "request_type": "service",
               "consent_given": True, "consent_language": "ar"}
    r = client.post("/api/leads", json=payload)
    assert r.status_code == 201, r.text
    assert r.json()["distribution"]["assigned_count"] == 1
    r2 = client.post("/api/leads", json={**payload, "consent_given": False})
    assert r2.status_code == 201
    assert r2.json()["distribution"]["assigned_count"] == 0
