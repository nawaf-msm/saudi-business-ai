"""Handover fixes (2026-12-30): multi-intent tasks, missing_information
sanitization, expanded categories, Critical urgency, safe draft replies,
and the Ollama "think": False payload fix.

Model outputs here are SIMULATED (fake opener returning canned JSON);
no real model is called.  Live verification with qwen3:8b happens on
Nawaf's laptop.
"""
import io
import json
import os

os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")
os.environ.pop("OLLAMA_URL", None)

from ai_service import OllamaProvider, analyze_lead


def _simulated_provider(model_json, capture=None):
    body = json.dumps({"response": json.dumps(model_json)}).encode()

    def fake_opener(request, timeout=None):
        if capture is not None:
            capture.update(json.loads(request.data.decode()))
        return io.BytesIO(body)

    return OllamaProvider(base_url="http://localhost:11434", model="qwen3:8b",
                          opener=fake_opener)


def _model_json(**overrides):
    base = {
        "customer_name": "", "contact_phone": "", "contact_email": "",
        "company": "", "requested_service": "", "industry": "",
        "problem_description": "", "category": "Other",
        "classification_explanation": "", "urgency_level": "Normal",
        "urgency_reason": "", "missing_information": [],
        "suggested_response": "", "tasks": [],
    }
    base.update(overrides)
    return base


# --- 1. missing_information: no contradictions, email/industry optional ----

def test_extracted_industry_is_not_reported_missing():
    # Nawaf's camera test: industry=Logistics extracted AND listed missing.
    provider = _simulated_provider(_model_json(
        customer_name="أحمد", company="شركة المستودعات", industry="Logistics",
        category="Security & Surveillance", urgency_level="Normal",
        problem_description="تركيب 25 كاميرا مراقبة لمستودع",
        missing_information=["industry", "company", "email", "location"],
        suggested_response="السلام عليكم، سيتم تحويل طلبكم للفريق المختص لمراجعته، وسنتواصل معكم عند توفر التحديث.",
        tasks=[{"category": "Security & Surveillance",
                "description": "تركيب 25 كاميرا مراقبة لمستودع وربطها بغرفة تحكم",
                "urgency_level": "Normal"}],
    ))
    r = analyze_lead("نبي تركيب 25 كاميرا مراقبة لمستودع وربطها بغرفة تحكم، ونبي عرض سعر قبل نهاية الأسبوع",
                     name="أحمد", phone="0501234567", service="تركيب كاميرات",
                     provider=provider)
    missing = r["extracted_information"]["missing_information"]
    assert "industry" not in missing
    assert "company" not in missing      # extracted already
    assert "email" not in missing        # never mandatory
    assert "location" in missing         # on-site work, city truly absent
    assert r["category"] == "Security & Surveillance"


def test_email_and_industry_never_mandatory_in_fallback():
    r = analyze_lead("الفاتورة الأخيرة فيها مبلغ مو مفهوم ونبي أحد يراجعها",
                     name="أحمد", phone="0501234567", service="مراجعة فاتورة")
    missing = r["extracted_information"]["missing_information"]
    assert "email" not in missing and "industry" not in missing
    assert "location" not in missing     # billing is not on-site work
    assert r["category"] == "Billing"


# --- 2. multi-intent tasks ---------------------------------------------------

SAUDI_MULTI = ("يا جماعة النت عندنا يفصل كل شوي من الصباح، وبرضو الفاتورة "
               "الأخيرة فيها مبلغ مو مفهوم ونبي أحد يراجعها لنا.")


def test_saudi_dialect_multi_intent_simulated_model():
    provider = _simulated_provider(_model_json(
        category="Telecommunications", urgency_level="High",
        problem_description="انقطاع النت ومبلغ فاتورة غير مفهوم",
        tasks=[
            {"category": "Telecommunications",
             "description": "النت يفصل كل شوي من الصباح", "urgency_level": "High"},
            {"category": "Billing",
             "description": "مبلغ غير مفهوم في الفاتورة الأخيرة", "urgency_level": "Normal"},
        ],
        suggested_response="السلام عليكم، يعطيكم العافية. سيتم تحويل طلبكم للفريق المختص لمراجعته، وسنتواصل معكم عند توفر التحديث.",
    ))
    r = analyze_lead(SAUDI_MULTI, name="أحمد", phone="0501234567",
                     service="دعم", provider=provider)
    assert r["category"] == "Telecommunications"          # main category kept
    assert [t["category"] for t in r["tasks"]] == ["Telecommunications", "Billing"]
    assert r["tasks"][0]["urgency"] == "High"
    assert r["tasks"][1]["priority"] == "Normal"


def test_saudi_dialect_multi_intent_fallback_not_ai():
    r = analyze_lead(SAUDI_MULTI, name="أحمد", phone="0501234567", service="دعم")
    assert r["is_ai"] is False and r["source"] == "fallback_keyword"
    assert [t["category"] for t in r["tasks"]] == ["Telecommunications", "Billing"]
    assert r["urgency"]["level"] == "High"


def test_english_and_chinese_multi_intent_fallback():
    en = analyze_lead("Our internet is down and also the last invoice amount is unclear",
                      name="Sara", phone="0501234567", service="Support")
    assert [t["category"] for t in en["tasks"]] == ["Telecommunications", "Billing"]
    zh = analyze_lead("我们的网络中断了，另外账单金额不清楚",
                      name="李伟", phone="0501234567", service="支持")
    assert [t["category"] for t in zh["tasks"]] == ["Telecommunications", "Billing"]


def test_model_without_tasks_gets_single_task():
    provider = _simulated_provider(_model_json(
        category="Automation", problem_description="Manual orders",
        suggested_response="Hello, your request will be forwarded to the specialist team for review."))
    r = analyze_lead("We need automation for manual orders", name="Nora",
                     phone="0501234567", service="Automation", provider=provider)
    assert len(r["tasks"]) == 1
    assert r["tasks"][0]["category"] == "Automation"


# --- 3. expanded categories in fallback --------------------------------------

def test_cameras_classify_as_security_not_automation():
    r = analyze_lead("نبي تركيب 25 كاميرا مراقبة لمستودع وربطها بغرفة تحكم",
                     name="أحمد", phone="0501234567", service="تركيب كاميرات")
    assert r["category"] == "Security & Surveillance"


# --- 4. Critical urgency ------------------------------------------------------

def test_critical_complete_outage_stops_work():
    r = analyze_lead("الإنترنت متوقف تماماً والموظفين لا يستطيعون العمل من الصباح",
                     name="أحمد", phone="0501234567", service="شبكة")
    assert r["urgency"]["level"] == "Critical"
    assert r["priority"] == "High"       # binary DB/dashboard compatibility
    assert r["tasks"][0]["urgency"] == "Critical"


def test_critical_accepted_from_simulated_model():
    provider = _simulated_provider(_model_json(
        category="Telecommunications", urgency_level="Critical",
        problem_description="Complete outage, work stopped",
        suggested_response="Hello, your request will be forwarded to the specialist team for priority review."))
    r = analyze_lead("Everything is down and work has stopped", name="Sara",
                     phone="0501234567", service="Network", provider=provider)
    assert r["urgency"]["level"] == "Critical"


# --- 5. forbidden-promise drafts are replaced --------------------------------

def test_forbidden_promise_arabic_draft_replaced():
    provider = _simulated_provider(_model_json(
        category="Telecommunications", urgency_level="High",
        suggested_response="السلام عليكم، تم حل المشكلة وبدأنا العمل عليها وراجعنا الشبكة."))
    r = analyze_lead("النت يفصل كل شوي", name="أحمد", phone="0501234567",
                     service="شبكة", provider=provider)
    assert "تم حل" not in r["suggested_response"]
    assert "بدأنا" not in r["suggested_response"]
    assert "سيتم تحويل طلبكم للفريق المختص لمراجعته" in r["suggested_response"]


def test_forbidden_promise_english_draft_replaced():
    provider = _simulated_provider(_model_json(
        category="Telecommunications", urgency_level="High",
        suggested_response="Hello Sara, we have fixed the issue and we guarantee it."))
    r = analyze_lead("Our network is down", name="Sara", phone="0501234567",
                     service="Network", provider=provider)
    assert "we have fixed" not in r["suggested_response"].lower()
    assert "forwarded to the specialist team" in r["suggested_response"]


# --- 6. Ollama payload: think False + prompt rules ---------------------------

def test_ollama_payload_think_false_and_prompt_rules():
    capture = {}
    provider = _simulated_provider(_model_json(category="Other"), capture)
    analyze_lead(SAUDI_MULTI, name="أحمد", phone="0501234567",
                 service="دعم", provider=provider)
    assert capture["think"] is False
    assert capture["stream"] is False
    assert capture["format"] == "json"
    prompt = capture["prompt"]
    assert "tasks" in prompt and "Critical" in prompt
    assert "Security & Surveillance" in prompt and "Billing" in prompt
    assert "سيتم تحويل طلبكم للفريق المختص" in prompt
