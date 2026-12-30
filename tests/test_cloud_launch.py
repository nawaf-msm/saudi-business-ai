"""Cloud-launch guards: daily external-AI cap + lead survival on AI outage.

MOCK transport only -- no network, no real model, no real key, no real
customer data.
"""
import io
import json
import os

import pytest

os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")

from ai_service import (  # noqa: E402
    AISettings, ExternalAIProvider, ProviderDailyLimit, analyze_lead,
    reset_external_daily_counter,
)

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
MODEL_JSON = {
    "customer_name": "Test", "contact_phone": "", "contact_email": "",
    "company": "", "requested_service": "دعم فني", "industry": "",
    "problem_description": "النت يفصل", "category": "Telecommunications",
    "classification_explanation": "انقطاع.", "urgency_level": "High",
    "urgency_reason": "تأثر العمل.", "missing_information": [],
    "tasks": [{"category": "Telecommunications",
               "description": "انقطاع النت", "urgency": "High"}],
    "suggested_response": "سيتم تحويل طلبكم للفريق المختص لمراجعته.",
}


@pytest.fixture(autouse=True)
def _reset_counter():
    reset_external_daily_counter()
    yield
    reset_external_daily_counter()


def _settings(limit):
    return AISettings.from_env({
        "AI_PROVIDER": "external", "EXTERNAL_AI_ENABLED": "true",
        "EXTERNAL_AI_ALLOW_CUSTOMER_DATA": "true",
        "EXTERNAL_AI_URL": GROQ_URL, "EXTERNAL_AI_MODEL": "qwen/qwen3.8-27b",
        "EXTERNAL_AI_API_KEY": "test-key",
        "EXTERNAL_AI_DAILY_LIMIT": str(limit)})


def _opener(calls):
    def opener(request, timeout=None):
        calls.append(request)
        body = {"choices": [{"message": {
            "content": json.dumps(MODEL_JSON, ensure_ascii=False)}}]}
        return io.BytesIO(json.dumps(body).encode())
    return opener


def test_daily_limit_default_and_env_parsing():
    assert AISettings.from_env({}).external_daily_limit == 90
    assert _settings(5).external_daily_limit == 5
    assert _settings(0).external_daily_limit == 0
    with pytest.raises(Exception):
        _settings(-1)


def test_daily_cap_blocks_extra_calls_and_falls_back_labelled():
    calls = []
    provider = ExternalAIProvider(settings=_settings(2), opener=_opener(calls))
    for _ in range(2):
        result = analyze_lead("النت يفصل كل شوي", name="Test",
                              phone="0500000000", provider=provider)
        assert result["source"] == "groq" and result["is_ai"] is True
    # Third analysis: cap reached -> labelled fallback, no network call.
    result = analyze_lead("النت يفصل كل شوي", name="Test",
                          phone="0500000000", provider=provider)
    assert len(calls) == 2
    assert result["source"] == "fallback_keyword"
    assert result["is_ai"] is False
    assert "Daily external AI limit" in (result.get("fallback_reason") or "")
    assert result["auto_send"] is False


def test_daily_cap_zero_disables_cap():
    calls = []
    provider = ExternalAIProvider(settings=_settings(0), opener=_opener(calls))
    for _ in range(3):
        provider.analyze("النت يفصل", name="Test", phone="0500000000")
    assert len(calls) == 3


def test_provider_raises_daily_limit_directly():
    calls = []
    provider = ExternalAIProvider(settings=_settings(1), opener=_opener(calls))
    provider.analyze("النت يفصل", name="Test", phone="0500000000")
    with pytest.raises(ProviderDailyLimit):
        provider.analyze("النت يفصل", name="Test", phone="0500000000")
    assert len(calls) == 1


def test_lead_survives_ai_outage(tmp_path, monkeypatch):
    """AI down (provider raises) -> lead still created and stored."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    import app as app_module
    from fastapi.testclient import TestClient

    def boom(*a, **k):
        raise RuntimeError("model down")

    monkeypatch.setattr(app_module, "analyze_lead", boom)
    app_module.init_db()
    client = TestClient(app_module.app)
    resp = client.post("/api/leads", json={
        "name": "Test User", "phone": "0500000000",
        "service": "دعم فني", "details": "النت يفصل من الصباح", "city": "riyadh"})
    assert resp.status_code == 201
    lead = resp.json()
    assert lead["name"] == "Test User"
    # Initial keyword classification stays stored; no analysis, no loss.
    assert lead["category"]
    assert lead.get("ai_analysis") is None
