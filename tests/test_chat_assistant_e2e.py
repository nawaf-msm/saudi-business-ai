"""End-to-end visitor flows: technical-solution form, chat escalation,
and the real chat interface (bubbles, context, streaming, 3 languages)."""
import io, json, os, re, uuid
os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")
from fastapi.testclient import TestClient
import pytest
import ai_service, app as m, tenancy

client = TestClient(m.app)
TAG = uuid.uuid4().hex[:8]

@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    original = m.DB_PATH
    m.DB_PATH = tmp_path / "chat-e2e.db"
    m._RATE_BUCKETS.clear()
    monkeypatch.setenv("AI_PROVIDER", "fallback")
    m.init_db()
    yield
    m.DB_PATH = original

def make_company(name, specialty="telecom-networks", city="riyadh", status="active"):
    with m.db() as conn:
        tenancy.init_tenancy(conn)
        cid = tenancy.create_company(conn, f"{name}-{TAG}", status=status,
                                     subscription_status="trial",
                                     subscription_expires_at="2099-01-01")
        tenancy.set_company_specialties(conn, cid, [specialty])
        tenancy.set_company_cities(conn, cid, [city])
        email = f"{name.lower()}-{TAG}@example.sa"
        tenancy.create_user(conn, email, "company-pass-123",
                            role="company_admin", company_id=cid)
    return cid, email

def company_client(email):
    c = TestClient(m.app)
    r = c.post("/company/login", data={"email": email, "password": "company-pass-123"})
    assert r.status_code in (200, 303), r.text
    return c

def admin_client():
    c = TestClient(m.app)
    r = c.post("/login", data={"email": os.environ["ADMIN_EMAIL"],
                               "password": os.environ["ADMIN_PASSWORD"]})
    assert r.status_code in (200, 303)
    return c

# 1) Technical-solution visitor flow: internal form -> AI classify ->
#    consent/specialty/city -> max 3 -> dashboards, isolation.
def test_technical_solution_visitor_flow_end_to_end():
    home = client.get("/").text
    assert 'href="#leadForm"' in home and 'id="leadForm"' in home
    # No WhatsApp for technical solution / consultation / service requests.
    for m_ in re.finditer(r'href="https://wa\.me/[^"]*"[^>]*>([^<]*)', home):
        assert "شكوى" in m_.group(0) or "اقتراح" in m_.group(0)
    companies = [make_company(f"Match{i}") for i in range(5)]
    wrong_city, _ = make_company("JeddahCo", city="jeddah")
    wrong_spec, _ = make_company("OtherCo", specialty="automation-smart")
    pending, _ = make_company("PendingCo", status="pending")
    payload = {"name": "زائر حل تقني", "phone": "0501234567",
               "service": "حل تقني لشبكة مكتب",
               "details": "النت يفصل كل شوي من الصباح والموظفون متوقفون عن العمل",
               "city": "riyadh", "request_type": "service",
               "consent_given": True, "consent_language": "ar"}
    r = client.post("/api/leads", json=payload)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["distribution"]["assigned_count"] == 3  # hard cap
    assert body["customer_summary"]["shared_with_count"] == 3
    assert body["customer_summary"]["max_companies"] == 3
    assert body["ai_analysis"]["classification"]["category"]  # classified
    assert body["ai_analysis"]["source"] == "fallback_keyword"  # labelled locally
    lead_id = body["id"]
    with m.db() as conn:
        assigned = [row["company_id"] for row in conn.execute(
            "SELECT company_id FROM lead_assignments WHERE lead_id=?", (lead_id,)).fetchall()]
    assert len(assigned) == 3
    assert wrong_city not in assigned and wrong_spec not in assigned
    assert pending not in assigned
    # Assigned company sees it; unassigned company does not (isolation).
    assigned_email = [e for cid, e in companies if cid in assigned][0]
    unassigned_email = [e for cid, e in companies if cid not in assigned][0]
    seen = company_client(assigned_email).get("/api/leads").json()
    assert any(x["id"] == lead_id for x in seen)
    unseen = company_client(unassigned_email).get("/api/leads").json()
    assert all(x["id"] != lead_id for x in unseen)
    # Admin sees distribution + consent.
    admin = admin_client()
    rows = admin.get("/api/leads").json()
    row = [x for x in rows if x["id"] == lead_id][0]
    assert row["assigned_count"] == 3 and row["consent_given"]
    # Without consent: saved privately, zero distribution.
    r2 = client.post("/api/leads", json={**payload, "consent_given": False,
                                         "name": "زائر بلا موافقة"})
    assert r2.status_code == 201
    assert r2.json()["distribution"]["assigned_count"] == 0
    assert r2.json()["distribution_status"] == "not_shared_no_consent"

# 2) Escalation via chat stream: clarify -> private follow-up -> SMTP email
#    -> admin dashboard status/details -> never a company lead.
def test_chat_escalation_stream_email_admin_no_company(monkeypatch):
    sent = {}
    class FakeSMTP:
        def __init__(self, host, port, timeout=None): sent["host"] = host
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def starttls(self): sent["tls"] = True
        def login(self, u, p): sent["login"] = u
        def send_message(self, msg): sent["msg"] = msg
    monkeypatch.setenv("SMTP_HOST", "smtp.local.test")
    monkeypatch.setenv("SMTP_FROM", "platform@example.sa")
    monkeypatch.setenv("ADMIN_NOTIFICATION_EMAIL", "admin@example.sa")
    monkeypatch.setattr(m.smtplib, "SMTP", FakeSMTP)
    make_company("EscalationWatcher")
    with m.db() as conn:
        leads_before = conn.execute("SELECT COUNT(*) c FROM leads").fetchone()["c"]
    # Non-FAQ question + fallback model = unreliable -> escalation.
    r = client.post("/api/consultation/stream", json={
        "message": "عندي عطل معقد في منظومة خاصة أحتاج تشخيصاً دقيقاً لموقعي",
        "language": "ar", "history": [], "contact_email": "visitor@example.sa"})
    assert r.status_code == 200 and "text/event-stream" in r.headers["content-type"]
    assert "event: thinking" in r.text and "event: chunk" in r.text
    done = json.loads(re.search(r"event: done\ndata: (.+)", r.text).group(1))
    assert done["reliable"] is False and done["needs_followup"] is True
    assert "لا أستطيع" in done["answer"]  # clarified to visitor
    assert done["followup_id"] and done["followup_status"] == "new"
    assert done["admin_email_status"] == "sent"
    assert done["shared_with_companies"] is False
    assert sent["msg"]["To"] == "admin@example.sa"
    assert "must not be shared with companies" in sent["msg"].get_content()
    with m.db() as conn:
        assert conn.execute("SELECT COUNT(*) c FROM leads").fetchone()["c"] == leads_before
        assert conn.execute("SELECT COUNT(*) c FROM lead_assignments").fetchone()["c"] == 0
    admin = admin_client()
    rows = admin.get("/api/admin/consultation-followups").json()["followups"]
    row = [x for x in rows if x["id"] == done["followup_id"]][0]
    assert row["status"] == "new" and row["email_status"] == "sent"
    assert "عطل معقد" in row["question"]
    assert "متابعة الاستشارات الخاصة" in admin.get("/admin/dashboard").text
    upd = admin.patch(f"/api/admin/consultation-followups/{done['followup_id']}",
                      json={"status": "resolved"})
    assert upd.status_code == 200 and upd.json()["status"] == "resolved"

# 3) Chat interface: bubbles/composer/suggestions/typing, 3 languages RTL/LTR.
def test_chat_interface_three_languages():
    ar = client.get("/consultation?lang=ar").text
    en = client.get("/consultation?lang=en").text
    zh = client.get("/consultation?lang=zh").text
    for html in (ar, en, zh):
        assert 'class="chat-shell"' in html and 'id="messages"' in html
        assert 'class="composer"' in html and 'id="composer"' in html
        assert "msg.user" in html and "msg.assistant" in html  # bubbles
        assert "typing" in html and "sessionStorage" in html  # thinking + session
        assert "/api/consultation/stream" in html
        assert "wa.me" not in html
    assert 'dir="rtl"' in ar and 'dir="ltr"' in en and 'dir="ltr"' in zh
    assert "المساعد يفكر" in ar and "Assistant is thinking" in en and "助手思考中" in zh

# 4) Sequential questions keep context (fallback FAQ + Groq prompt history).
def test_chat_sequential_context_three_languages():
    cases = [
        ("ar", "ما الخدمات المتاحة؟", "وكم سعرها؟", "149"),
        ("en", "What services are available?", "And what is its price?", "149"),
        ("zh", "提供哪些服务？", "价格是多少？", "149"),
    ]
    for lang, q1, q2, expected in cases:
        r1 = client.post("/api/consultation/stream",
                         json={"message": q1, "language": lang, "history": []})
        d1 = json.loads(re.search(r"event: done\ndata: (.+)", r1.text).group(1))
        assert d1["reliable"] is True and d1["followup_id"] is None
        history = [{"role": "user", "content": q1},
                   {"role": "assistant", "content": d1["answer"][:500]}]
        r2 = client.post("/api/consultation/stream",
                         json={"message": q2, "language": lang, "history": history})
        d2 = json.loads(re.search(r"event: done\ndata: (.+)", r2.text).group(1))
        assert expected in d2["answer"], (lang, d2)
        assert d2["source"] == "fallback_keyword" and d2["is_ai"] is False

def test_groq_prompt_includes_history_and_no_action_claims():
    seen = {}
    settings = ai_service.AISettings(
        provider="external", external_enabled=True,
        external_allow_customer_data=True,
        external_url="https://api.groq.com/openai/v1/chat/completions",
        external_model="test-model", external_api_key="test",
        external_daily_limit=0)
    def opener(request, timeout=None):
        seen["body"] = json.loads(request.data.decode())
        body = {"choices": [{"message": {"content": json.dumps({
            "answer": "الخطة الثانية هي الأعمال.", "reliable": True,
            "needs_followup": False, "reason": ""}, ensure_ascii=False)}}]}
        return io.BytesIO(json.dumps(body).encode())
    r = ai_service.answer_consultation(
        "وماذا عن الثانية؟", language="ar",
        history=[{"role": "user", "content": "ما الأسعار؟"},
                 {"role": "assistant", "content": "149 و349 و799"}],
        settings=settings, opener=opener)
    prompt = seen["body"]["messages"][0]["content"]
    assert "Prior conversation" in prompt and "349" in prompt
    assert "never claim an action was performed" in prompt
    assert r["source"] == "groq" and r["is_ai"] is True

# 5) Errors: invalid payload rejected; stream error event on provider crash.
def test_chat_errors(monkeypatch):
    assert client.post("/api/consultation/stream",
                       json={"message": "", "language": "ar"}).status_code == 422
    assert client.post("/api/consultation/stream", json={
        "message": "سؤال", "language": "ar",
        "history": [{"role": "system", "content": "x"}]}).status_code == 422
    def boom(*a, **k): raise RuntimeError("down")
    monkeypatch.setattr(m, "answer_consultation", boom)
    r = client.post("/api/consultation/stream",
                    json={"message": "سؤال عام", "language": "ar", "history": []})
    assert "event: error" in r.text
