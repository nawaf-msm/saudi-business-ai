"""Pre-launch final test suite (2026-12-30 audit).

IMPORTANT: there is no Ollama server in this environment.  Model-path
tests use a MOCK transport returning canned JSON -- they verify our
parsing/validation/safety code, NOT live Qwen3:8B quality.  Live-model
verification must run on Nawaf's laptop.  All data here is fictional.
"""
import io
import json
import os
import urllib.error

os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")
# Force the labelled keyword fallback for deterministic scenario tests.
os.environ["AI_PROVIDER"] = "fallback"

from fastapi.testclient import TestClient  # noqa: E402

import ai_service  # noqa: E402
import app as m  # noqa: E402

m.init_db()
NAME, PHONE = "عميل تجريبي", "0500000000"


def fb(message, service="", **kw):
    return ai_service.analyze_lead(
        message, name=kw.get("name", NAME), phone=kw.get("phone", PHONE),
        company=kw.get("company", ""), service=service)


# --- 12 documented scenarios -------------------------------------------------

def test_01_cameras():
    r = fb("نبي تركيب 25 كاميرا مراقبة لمستودع وربطها بغرفة تحكم، ونبي عرض سعر قبل نهاية الأسبوع",
           service="تركيب كاميرات", company="شركة تجريبية")
    assert r["category"] == "Security & Surveillance"
    assert r["urgency"]["level"] == "Normal"
    assert "industry" not in r["extracted_information"]["missing_information"]
    assert "email" not in r["extracted_information"]["missing_information"]


def test_02_internet_outage():
    r = fb("الإنترنت ينقطع بشكل متكرر منذ الصباح والموظفون متأثرون", service="إنترنت")
    assert r["category"] == "Telecommunications"
    assert r["urgency"]["level"] in ("High", "Critical")
    assert r["language"] == "ar"


def test_03_billing():
    r = fb("الفاتورة الأخيرة فيها مبلغ غير مفهوم ونبي أحد يراجعها لنا", service="فاتورة")
    assert r["category"] == "Billing"
    assert r["urgency"]["level"] == "Normal"


def test_04_multi_intent_saudi():
    r = fb("يا جماعة النت عندنا يفصل كل شوي من الصباح، وبرضو الفاتورة الأخيرة فيها مبلغ مو مفهوم ونبي أحد يراجعها لنا",
           service="دعم")
    cats = {t["category"] for t in r["tasks"]}
    assert "Telecommunications" in cats and "Billing" in cats
    assert len(r["tasks"]) >= 2


def test_05_saudi_dialect():
    r = fb("النت يفصل عندنا كل شوي وما يثبت", service="نت")
    assert r["language"] == "ar" and r["category"] == "Telecommunications"


def test_06_english():
    r = fb("We need a new switch with VLAN and routing configuration for our office",
           service="Networking")
    assert r["language"] == "en" and r["category"] == "Networking"


def test_07_chinese():
    r = fb("我们办公室的网络经常中断，员工无法正常使用", service="网络")
    assert r["language"] == "zh" and r["category"] == "Telecommunications"


def test_08_incomplete():
    r = ai_service.analyze_lead("أحتاج مساعدة", name="", phone="", service="")
    missing = r["extracted_information"]["missing_information"]
    assert "customer_name" in missing and "contact_information" in missing
    assert "problem_details" in missing
    assert r["suggested_response"]  # safe draft still produced


def test_09_emergency_critical():
    r = fb("توقف كامل للإنترنت في المكتب والعمل متوقف تماماً", service="إنترنت")
    assert r["urgency"]["level"] == "Critical" and r["priority"] == "High"


def test_10_normal_low_inquiry():
    r = fb("استفسار فقط عن تمديد ألياف لاحقاً، بدون عجلة", service="ألياف")
    assert r["urgency"]["level"] == "Low"


def test_11_unintelligible():
    r = fb("asdf qwer zxcv", service="xyz")
    assert r["category"] == "Other" and r["is_ai"] is False
    assert r["auto_send"] is False and r["human_approval_required"] is True


def test_12_provider_down_falls_back_labelled():
    def boom(request, timeout=None):
        raise urllib.error.URLError("connection refused")
    provider = ai_service.OllamaProvider(
        base_url="http://127.0.0.1:11434", model="qwen3:8b", opener=boom)
    r = ai_service.analyze_lead("النت يفصل كل شوي", name=NAME, phone=PHONE,
                                service="نت", provider=provider)
    assert r["source"] == "fallback_keyword" and r["is_ai"] is False
    assert r["fallback_reason"]


def test_12b_provider_timeout_falls_back_labelled():
    def slow(request, timeout=None):
        raise TimeoutError("timed out")
    provider = ai_service.OllamaProvider(
        base_url="http://127.0.0.1:11434", model="qwen3:8b", timeout=1, opener=slow)
    r = ai_service.analyze_lead("النت يفصل", name=NAME, phone=PHONE,
                                service="نت", provider=provider)
    assert r["is_ai"] is False and "timed out" in r["fallback_reason"]


# --- mock-model path (NOT a live model) --------------------------------------

def _mock_ollama(payload_dict):
    body = json.dumps({"response": json.dumps(payload_dict, ensure_ascii=False)}).encode()
    def opener(request, timeout=None):
        sent = json.loads(request.data.decode())
        assert sent["think"] is False and sent["format"] == "json"
        return io.BytesIO(body)
    return ai_service.OllamaProvider(
        base_url="http://127.0.0.1:11434", model="qwen3:8b", opener=opener)


def test_mock_model_multi_intent_and_missing_sanitized():
    provider = _mock_ollama({
        "customer_name": NAME, "contact_phone": PHONE, "contact_email": "",
        "company": "شركة تجريبية", "requested_service": "دعم",
        "industry": "Logistics", "problem_description": "نت وفاتورة",
        "category": "Telecommunications", "classification_explanation": "x",
        "urgency_level": "High", "urgency_reason": "y",
        "missing_information": ["industry", "email", "company"],
        "suggested_response": "السلام عليكم، سيتم تحويل طلبكم للفريق المختص لمراجعته، وسنتواصل معكم عند توفر التحديث.",
        "tasks": [
            {"category": "Telecommunications", "description": "انقطاع النت", "urgency_level": "High"},
            {"category": "Billing", "description": "مراجعة الفاتورة", "urgency_level": "Normal"},
        ]})
    r = ai_service.analyze_lead("النت يفصل وبرضو الفاتورة فيها مبلغ مو مفهوم",
                                name=NAME, phone=PHONE, company="شركة تجريبية",
                                service="دعم", provider=provider)
    assert r["is_ai"] is True and r["source"] == "ollama" and r["model"] == "qwen3:8b"
    assert len(r["tasks"]) == 2
    missing = r["extracted_information"]["missing_information"]
    assert "industry" not in missing and "company" not in missing


def test_mock_model_forbidden_promise_replaced():
    provider = _mock_ollama({
        "category": "Telecommunications", "urgency_level": "High",
        "missing_information": [],
        "suggested_response": "تم حل المشكلة وبدأنا العمل، نضمن لكم الحل اليوم.",
        "tasks": []})
    r = ai_service.analyze_lead("النت يفصل كل شوي من الصباح", name=NAME,
                                phone=PHONE, service="نت", provider=provider)
    assert "تم حل" not in r["suggested_response"]
    assert "سيتم تحويل طلبكم" in r["suggested_response"]


def test_mock_model_oversized_and_bad_contact_capped():
    provider = _mock_ollama({
        "category": "Other", "urgency_level": "Normal",
        "contact_email": "not-an-email", "contact_phone": "call me maybe",
        "problem_description": "x" * 5000, "missing_information": [],
        "suggested_response": "y" * 5000, "tasks": []})
    r = ai_service.analyze_lead("طلب تجريبي طويل بما يكفي للتحليل", name=NAME,
                                phone=PHONE, service="تجربة", provider=provider)
    ex = r["extracted_information"]
    assert ex["contact_information"]["email"] == ""
    assert ex["contact_information"]["phone"] == PHONE
    assert len(ex["problem_description"]) <= 1000
    assert len(r["suggested_response"]) <= 2000


# --- API / system / security --------------------------------------------------

def client():
    return TestClient(m.app)


def admin_client():
    c = TestClient(m.app)
    r = c.post("/login", data={"email": "a@b.sa", "password": "test-pass"},
               follow_redirects=False)
    assert r.status_code == 303
    return c


def test_health_reports_database():
    r = client().get("/api/health")
    assert r.status_code == 200 and r.json()["database"] == "ok"


def test_create_retrieve_status_analyze_flow():
    c = client()
    r = c.post("/api/leads", json={"name": NAME, "phone": PHONE,
                                   "company": "شركة تجريبية",
                                   "service": "تركيب كاميرات مراقبة",
                                   "details": "نبي تركيب كاميرات لمستودع في الرياض", "city": "riyadh"})
    assert r.status_code == 201
    lead = r.json()
    assert lead["category"] == "Security & Surveillance"
    assert lead["ai_analysis"]["auto_send"] is False
    admin = admin_client()
    ids = [x["id"] for x in admin.get("/api/leads").json()]
    assert lead["id"] in ids
    r = admin.patch(f"/api/leads/{lead['id']}/status", json={"status": "In Progress"})
    assert r.status_code == 200 and r.json()["status"] == "In Progress"
    r = admin.post(f"/api/leads/{lead['id']}/analyze")
    assert r.status_code == 200 and r.json()["ai_analysis"]


def test_unauthorized_everywhere():
    c = client()
    assert c.get("/api/leads").status_code == 401
    assert c.get("/api/export.csv").status_code == 401
    assert c.get("/api/stats").status_code == 401
    assert c.patch("/api/leads/1/status", json={"status": "Closed"}).status_code == 401
    assert c.post("/api/leads/1/analyze").status_code == 401
    r = c.get("/dashboard", follow_redirects=False)
    assert r.status_code == 303 and "/login" in r.headers["location"]


def test_validation_and_honeypot():
    c = client()
    assert c.post("/api/leads", json={"name": "  ", "phone": PHONE,
                                      "service": "نت"}).status_code == 422
    assert c.post("/api/leads", json={"name": NAME, "phone": "abc",
                                      "service": "نت"}).status_code == 422
    assert c.post("/api/leads", json={"name": NAME, "phone": PHONE, "service": "نت",
                                      "website": "http://spam.example"}).status_code == 400


def test_login_wrong_tampered_session_and_logout():
    c = client()
    assert c.post("/login", data={"email": "a@b.sa", "password": "wrong"},
                  follow_redirects=False).status_code == 401
    c.cookies.set("session", "9999999999.deadbeef")
    assert c.get("/api/leads").status_code == 401
    admin = admin_client()
    assert admin.get("/api/leads").status_code == 200
    admin.post("/logout", follow_redirects=False)
    admin.cookies.clear()
    assert admin.get("/api/leads").status_code == 401


def test_security_headers_and_public_page_hides_data():
    c = client()
    r = c.get("/")
    assert r.status_code == 200
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert 'id="visits"' not in r.text and 'id="leads"' not in r.text
    assert "تقرير يومي" not in r.text  # no daily-report promise


def test_csv_formula_injection_neutralized():
    c = client()
    c.post("/api/leads", json={"name": "=2+5", "phone": PHONE, "service": "نت تجريبي", "city": "riyadh"})
    admin = admin_client()
    csv_text = admin.get("/api/export.csv").text
    assert "'=2+5" in csv_text


def test_rate_limit_unit():
    key = "unit-test-bucket"
    assert [m.rate_limited(key, 3, 60) for _ in range(4)] == [False, False, False, True]


def test_pg_inserted_id_plumbing():
    # psycopg3 has no cursor.lastrowid; Conn must surface the RETURNING/lastval id.
    cur = m.Cur(object(), inserted_id=42)
    assert cur.lastrowid == 42
