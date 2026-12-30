import io
import json
import os

os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")
os.environ.pop("OLLAMA_URL", None)  # no model configured in tests

from ai_service import OllamaProvider, analyze_lead, detect_language, extract_information


# --- language analysis: Arabic / English / Chinese -------------------------

def test_arabic_analysis():
    r = analyze_lead("عندي انقطاع عاجل في شبكة الألياف بالرياض، اسمي أحمد محمد",
                     phone="0501234567", service="صيانة شبكة")
    assert r["language"] == "ar"
    assert r["category"] == "Telecommunications"
    assert r["priority"] == "High"
    assert "السلام عليكم" in r["suggested_response"]
    assert r["classification"]["explanation"]
    assert r["urgency"]["reason"]


def test_english_analysis():
    r = analyze_lead("Our office network is down, this is urgent. My name is Sara Ali, "
                     "email sara@example.com", service="Network maintenance")
    assert r["language"] == "en"
    assert r["category"] == "Telecommunications"
    assert r["urgency"]["level"] == "High"
    assert r["suggested_response"].startswith("Hello Sara Ali")


def test_chinese_analysis():
    r = analyze_lead("我们的网络中断了，非常紧急，我叫李伟", phone="0501234567", service="网络维修")
    assert r["language"] == "zh"
    assert r["category"] == "Telecommunications"
    assert r["urgency"]["level"] == "High"
    assert "您好" in r["suggested_response"]
    assert detect_language("您好，我需要帮助") == "zh"


# --- extraction -------------------------------------------------------------

def test_extraction():
    ex = extract_information("My name is Omar Khalid, reach me at omar@test.sa or 0551234567",
                             service="Fiber installation")
    assert ex["customer_name"] == "Omar Khalid"
    assert ex["contact_information"]["email"] == "omar@test.sa"
    assert "551234567" in ex["contact_information"]["phone"]
    assert ex["requested_service"] == "Fiber installation"
    assert "location" in ex["missing_information"]


def test_missing_information_reported():
    r = analyze_lead("help", service="Support")
    assert "contact_information" in r["extracted_information"]["missing_information"]
    assert "problem_details" in r["extracted_information"]["missing_information"]


# --- priority ---------------------------------------------------------------

def test_priority_levels():
    assert analyze_lead("urgent outage now", service="Network")["urgency"]["level"] == "High"
    assert analyze_lead("no rush, whenever you can", service="Quote")["urgency"]["level"] == "Low"
    assert analyze_lead("please send a quotation for fiber", service="Fiber")["urgency"]["level"] == "Normal"


# --- fallback labelling / model failure ------------------------------------

def test_no_model_is_labelled_fallback_not_ai():
    r = analyze_lead("network issue", service="Network")
    assert r["source"] == "fallback_keyword"
    assert r["is_ai"] is False
    assert r["model"] is None
    assert r["fallback_reason"]
    assert r["human_approval_required"] is True
    assert r["auto_send"] is False


class _FailingProvider:
    def analyze(self, *a, **kw):
        raise ConnectionError("model down")


def test_model_failure_falls_back_labelled():
    r = analyze_lead("عطل عاجل في الشبكة", service="شبكة", provider=_FailingProvider())
    assert r["source"] == "fallback_keyword"
    assert r["is_ai"] is False
    assert "ConnectionError" in r["fallback_reason"]
    assert r["category"] == "Telecommunications"  # fallback still works


def test_ollama_provider_parses_real_model_json():
    model_json = {
        "customer_name": "Nora", "contact_phone": "", "contact_email": "",
        "company": "Acme", "requested_service": "Automation",
        "industry": "Retail & E-commerce", "problem_description": "Manual orders",
        "category": "Automation", "classification_explanation": "Order workflow automation.",
        "urgency_level": "Normal", "urgency_reason": "No outage mentioned.",
        "missing_information": ["location"],
        "suggested_response": "Hello Nora, thank you for contacting us.",
    }
    body = json.dumps({"response": json.dumps(model_json)}).encode()

    def fake_opener(request, timeout=None):
        assert request.full_url.endswith("/api/generate")
        sent = json.loads(request.data.decode())
        assert sent["model"] == "test-model"
        return io.BytesIO(body)

    provider = OllamaProvider(base_url="http://localhost:11434", model="test-model",
                              opener=fake_opener)
    r = analyze_lead("We need automation for manual orders", name="Nora",
                     service="Automation", provider=provider)
    assert r["source"] == "ollama"
    assert r["is_ai"] is True
    assert r["model"] == "test-model"
    assert r["category"] == "Automation"
    assert r["extracted_information"]["company"] == "Acme"
    assert r["suggested_response"].startswith("Hello Nora")


# --- app integration: saving + unauthorized --------------------------------

def _client():
    from fastapi.testclient import TestClient
    import app as m
    m.init_db()
    return m, TestClient(m.app)


def test_analysis_saved_with_lead_and_reanalyze():
    m, c = _client()
    resp = c.post("/api/leads", json={"name": "Test User", "phone": "0500000001",
                                      "company": "Acme", "service": "Network",
                                      "details": "Urgent network outage in Riyadh", "city": "riyadh"})
    assert resp.status_code == 201
    lead = resp.json()
    assert lead["ai_analysis"]["category"] == "Telecommunications"
    assert lead["ai_analysis"]["suggested_response"]
    assert lead["ai_analysis"]["human_approval_required"] is True

    # persisted in DB and visible to an authorized user
    login = c.post("/login", data={"email": "a@b.sa", "password": "test-pass"})
    assert login.status_code == 200
    leads = c.get("/api/leads").json()
    saved = next(x for x in leads if x["id"] == lead["id"])
    assert saved["ai_analysis"]["urgency"]["level"] == "High"
    assert saved["ai_analysis"]["extracted_information"]["customer_name"] == "Test User"

    again = c.post(f"/api/leads/{lead['id']}/analyze")
    assert again.status_code == 200
    assert again.json()["ai_analysis"]["source"] in ("ollama", "fallback_keyword")


def test_unauthorized_cannot_access_analyses():
    m, c = _client()
    assert c.get("/api/leads").status_code == 401
    assert c.post("/api/leads/1/analyze").status_code == 401
    assert c.get("/api/export.csv").status_code == 401


def test_login_page_trilingual():
    m, c = _client()
    html = c.get("/login").text
    assert "دخول الشركات" in html
    assert "Company Login" in html
    assert "企业登录" in html
    assert "langSwitch" in html
