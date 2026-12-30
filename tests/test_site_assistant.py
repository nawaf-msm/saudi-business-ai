import io, json, os, tempfile
os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")
os.environ["DATABASE_PATH"] = tempfile.mktemp(suffix=".db")
os.environ.pop("DATABASE_URL", None)
from fastapi.testclient import TestClient
import ai_service, app as appmod

client = TestClient(appmod.app)
FALLBACK = ai_service.AISettings(provider="fallback")

def test_arabic_fallback_services_prices_start_labelled():
    cases = [
        ("ما الخدمات المتاحة؟", "استشارة ذكية خاصة"),
        ("ما الأسعار المقترحة؟", "غير معتمدة أو مفعلة"),
        ("كيف أبدأ كشركة؟", "تسجيل الشركات"),
    ]
    for question, expected in cases:
        r = ai_service.answer_consultation(question, language="ar", settings=FALLBACK)
        assert expected in r["answer"]
        assert r["source"] == "fallback_keyword" and r["is_ai"] is False
        assert "البديل الاحتياطي الموسوم" in r["answer"]
        assert r["reliable"] is True and r["needs_followup"] is False

def test_english_fallback_services_prices_start_labelled():
    cases = [
        ("What services are available?", "private Arabic/English AI consultation"),
        ("What are the proposed prices?", "not approved, activated or purchasable"),
        ("How do I start as a company?", "company registration page"),
    ]
    for question, expected in cases:
        r = ai_service.answer_consultation(question, language="en", settings=FALLBACK)
        assert expected in r["answer"]
        assert r["source"] == "fallback_keyword" and r["is_ai"] is False
        assert "labelled fallback" in r["answer"]
        assert r["reliable"] is True and r["needs_followup"] is False

def test_groq_prompt_contains_documented_knowledge_and_unapproved_prices():
    seen = {}
    settings = ai_service.AISettings(
        provider="external", external_enabled=True,
        external_allow_customer_data=True,
        external_url="https://api.groq.com/openai/v1/chat/completions",
        external_model="test-model", external_api_key="test-key",
        external_daily_limit=0)
    def opener(request, timeout=None):
        seen["body"] = json.loads(request.data.decode())
        body = {"choices": [{"message": {"content": json.dumps({
            "answer": "Proposed prices are not approved yet.",
            "reliable": True, "needs_followup": False, "reason": ""})}}]}
        return io.BytesIO(json.dumps(body).encode())
    r = ai_service.answer_consultation(
        "What are the prices?", language="en", settings=settings, opener=opener)
    prompt = seen["body"]["messages"][0]["content"]
    assert "Starter SAR 149/month" in prompt
    assert "NOT approved, NOT activated and NOT purchasable" in prompt
    assert "WhatsApp and email are only for complaints" in prompt
    assert r["source"] == "groq" and r["is_ai"] is True

def test_assistant_pages_ar_en_contrast_and_no_soon_whatsapp():
    ar = client.get("/consultation?lang=ar").text
    en = client.get("/consultation?lang=en").text
    assert "مساعد عربي وإنجليزي داخل الموقع" in ar
    assert "Arabic &amp; English In-Site AI Assistant" in en or "Arabic & English In-Site AI Assistant" in en
    assert "ما الأسعار المقترحة؟" in ar and "What are the proposed prices?" in en
    # Chat interface: dark shell, readable bubbles, no white-on-white.
    assert "background:#090F1E" in ar and ".msg.assistant" in ar
    assert "background:#151F32;color:#F3F6FC" in ar
    assert ".msg.user" in ar and "background:#2563EB" in ar
    assert "background:#fff;padding:24px" not in ar
    home = client.get("/").text
    assert "مساعد عربي وإنجليزي فعلي داخل الموقع" in home
    for phrase in ("قريباً، وحالياً", "قريبا، وحاليا", "جاوبنا واتساب", "coming soon"):
        assert phrase not in home and phrase not in ar and phrase not in en
