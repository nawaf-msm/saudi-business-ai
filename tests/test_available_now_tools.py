import io
import json
import os
import uuid
import zlib

os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")

from fastapi.testclient import TestClient
import pytest

import ai_service
import app as m
import platform_features
import tenancy

TAG = uuid.uuid4().hex[:8]
NOW = "2026-12-30T12:00:00+00:00"


@pytest.fixture(autouse=True)
def isolated_db(tmp_path):
    original = m.DB_PATH
    m.DB_PATH = tmp_path / "available-now.db"
    m._RATE_BUCKETS.clear()
    m.init_db()
    yield
    m.DB_PATH = original


def make_company(name):
    with m.db() as conn:
        tenancy.init_tenancy(conn)
        cid = tenancy.create_company(conn, f"{name}-{TAG}", status="active",
                                     subscription_status="active")
        tenancy.set_company_specialties(conn, cid, ["telecom-networks"])
        tenancy.set_company_cities(conn, cid, ["riyadh"])
        email = f"{name.lower()}-{TAG}@example.sa"
        tenancy.create_user(conn, email, "company-pass-123",
                            role="company_admin", company_id=cid)
    return cid, email


def login(email):
    client = TestClient(m.app)
    r = client.post("/company/login", data={"email": email, "password": "company-pass-123"},
                    follow_redirects=False)
    assert r.status_code == 303
    return client


def make_assigned_lead(cid, priority="High"):
    with m.db() as conn:
        cur = conn.execute(
            "INSERT INTO leads (name,phone,company,service,details,category,priority,"
            "status,follow_up,created_at,city,consent_given,request_type) VALUES "
            "(?,'0500000000','','Network','Internet drops','Telecommunications',?,"
            "'New','',?,'riyadh',1,'service')", (f"Customer-{TAG}", priority, NOW))
        lead_id = cur.lastrowid
        conn.execute(
            "INSERT INTO lead_assignments (lead_id,company_id,status,sent_at,alert_priority,processing_status) "
            "VALUES (?,?,'accepted',?,1,'accepted')", (lead_id, cid, NOW))
    return lead_id


def test_homepage_tools_available_and_linked_without_coming_soon():
    html = TestClient(m.app).get("/").text
    for href in ("/automation-studio", "/business-intelligence",
                 "/document-intelligence", "/developer-portal"):
        assert f'href="{href}"' in html
    assert "قيد التطوير — غير متاح حالياً" not in html
    assert "In development — not available yet" not in html
    assert "开发中——尚不可用" not in html
    assert "متاح الآن: قواعد أتمتة" in html
    assert "كيف يعمل؟" in html and "كيف يشتغل؟" not in html


def test_tool_pages_require_company_and_render_trilingual():
    anon = TestClient(m.app)
    for path in ("/automation-studio", "/business-intelligence",
                 "/document-intelligence", "/developer-portal"):
        assert anon.get(path, follow_redirects=False).status_code == 303
        assert anon.get("/api/tools/business-intelligence").status_code == 401
    _, email = make_company("PagesCo")
    client = login(email)
    assert "استوديو الأتمتة" in client.get("/automation-studio").text
    assert "Business Intelligence" in client.get("/business-intelligence?lang=en").text
    assert "文档智能" in client.get("/document-intelligence?lang=zh").text
    assert "Developer Portal" in client.get("/developer-portal?lang=en").text


def test_automation_rule_saved_run_isolated_and_actions():
    cid, email = make_company("AutoCo")
    other_cid, other_email = make_company("AutoOther")
    lead = make_assigned_lead(cid)
    make_assigned_lead(other_cid)
    client = login(email)
    created = client.post("/api/tools/automation/rules", json={
        "name": "Urgent network", "condition_field": "priority",
        "condition_operator": "equals", "condition_value": "High",
        "action": "mark_contacted"})
    assert created.status_code == 201, created.text
    rule = created.json()
    run = client.post(f"/api/tools/automation/rules/{rule['id']}/run")
    assert run.status_code == 200 and run.json()["lead_ids"] == [lead]
    with m.db() as conn:
        assignment = tenancy.assignment_for(conn, lead, cid)
        assert assignment["processing_status"] == "contacted"
        assert conn.execute("SELECT COUNT(*) AS c FROM automation_runs").fetchone()["c"] == 1
    other = login(other_email)
    assert other.get("/api/tools/automation/rules").json()["rules"] == []
    assert other.post(f"/api/tools/automation/rules/{rule['id']}/run").status_code == 404
    assert client.patch(f"/api/tools/automation/rules/{rule['id']}",
                        json={"enabled": False}).json()["enabled"] is False
    assert client.post(f"/api/tools/automation/rules/{rule['id']}/run").status_code == 409
    assert client.delete(f"/api/tools/automation/rules/{rule['id']}").status_code == 200


def test_business_intelligence_actual_isolated_data():
    cid, email = make_company("BiCo")
    other_cid, _ = make_company("BiOther")
    make_assigned_lead(cid, "High")
    make_assigned_lead(cid, "Normal")
    make_assigned_lead(other_cid, "High")
    data = login(email).get("/api/tools/business-intelligence").json()
    assert data["total_requests"] == 2
    assert data["high_priority"] == 1
    assert data["accepted"] == 2
    assert data["by_city"] == {"riyadh": 2}
    assert data["by_day"] == {"2026-12-30": 2}


def test_document_text_pdf_fallback_private_and_limits(monkeypatch):
    _, email = make_company("DocCo")
    _, other_email = make_company("DocOther")
    monkeypatch.setattr(m, "analyze_document", lambda text, language="ar":
                        ai_service.analyze_document(
                            text, language=language,
                            settings=ai_service.AISettings(provider="fallback")))
    client = login(email)
    r = client.post("/api/tools/documents/analyze", data={
        "text": "يجب تسليم المشروع قبل 2027-01-15. قيمة العقد 50000 ريال. مطلوب مراجعة الشبكة.",
        "language": "ar"})
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["source"] == "fallback_keyword" and doc["is_ai"] is False
    assert "2027-01-15" in doc["analysis"]["dates"]
    assert doc["analysis"]["amounts"]
    assert login(other_email).get(f"/api/tools/documents/{doc['id']}").status_code == 404

    stream = zlib.compress(b"BT (Hello document) Tj ET")
    pdf = b"%PDF-1.4\n1 0 obj<</Length " + str(len(stream)).encode() + b">>stream\n" + stream + b"\nendstream endobj\n%%EOF"
    r = client.post("/api/tools/documents/analyze",
                    files={"file": ("note.pdf", pdf, "application/pdf")},
                    data={"language": "en"})
    assert r.status_code == 201 and "Hello document" in r.json()["extracted_text"]
    too_big = client.post("/api/tools/documents/analyze",
                          files={"file": ("big.txt", b"x" * (platform_features.MAX_DOCUMENT_BYTES + 1), "text/plain")})
    assert too_big.status_code == 422
    bad = client.post("/api/tools/documents/analyze",
                      files={"file": ("bad.exe", b"MZ123", "application/octet-stream")})
    assert bad.status_code == 422
    assert client.delete(f"/api/tools/documents/{doc['id']}").status_code == 200


def test_document_groq_shape_source():
    settings = ai_service.AISettings(
        provider="external", external_enabled=True,
        external_allow_customer_data=True,
        external_url="https://api.groq.com/openai/v1/chat/completions",
        external_model="test-model", external_api_key="test-key",
        external_daily_limit=0)
    def opener(request, timeout=None):
        body = {"choices": [{"message": {"content": json.dumps({
            "summary": "ملخص موثق", "key_points": ["نقطة"], "keywords": ["شبكة"],
            "dates": [], "amounts": [], "action_items": [], "risks": []},
            ensure_ascii=False)}}]}
        return io.BytesIO(json.dumps(body).encode())
    result = ai_service.analyze_document("نص المستند", language="ar",
                                         settings=settings, opener=opener)
    assert result["source"] == "groq" and result["is_ai"] is True
    assert result["summary"] == "ملخص موثق"


def test_developer_key_hashed_auth_scope_revoke_isolation():
    cid, email = make_company("DevCo")
    _, other_email = make_company("DevOther")
    make_assigned_lead(cid)
    client = login(email)
    created = client.post("/api/tools/developer/keys",
                          json={"name": "Integration", "expires_days": 30})
    assert created.status_code == 201, created.text
    raw = created.json()["api_key"]
    assert raw.startswith("sbai_")
    listed = client.get("/api/tools/developer/keys").json()["keys"]
    assert raw not in json.dumps(listed)
    with m.db() as conn:
        stored = conn.execute("SELECT key_hash FROM developer_api_keys").fetchone()["key_hash"]
    assert stored != raw and len(stored) == 64
    anon = TestClient(m.app)
    assert anon.get("/api/developer/v1/ping").status_code == 401
    headers = {"Authorization": f"Bearer {raw}"}
    assert anon.get("/api/developer/v1/ping", headers=headers).json()["ok"] is True
    summary = anon.get("/api/developer/v1/summary", headers=headers).json()
    assert summary["total_requests"] == 1 and summary["scope"] == "company"
    other = login(other_email)
    assert other.get("/api/tools/developer/keys").json()["keys"] == []
    key_id = created.json()["id"]
    assert other.post(f"/api/tools/developer/keys/{key_id}/revoke").status_code == 404
    assert client.post(f"/api/tools/developer/keys/{key_id}/revoke").status_code == 200
    assert anon.get("/api/developer/v1/ping", headers=headers).status_code == 401
