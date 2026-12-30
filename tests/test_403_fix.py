"""HTTP 403 fix tests: explicit headers + sanitized error excerpt. MOCK only."""
import io
import json
import logging
import urllib.error

from ai_service import (AISettings, ExternalAIProvider, OllamaProvider,
                        USER_AGENT, analyze_lead)

SECRET = "gsk_testsecret1234567890"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"


def _settings():
    return AISettings.from_env({
        "AI_PROVIDER": "external", "EXTERNAL_AI_ENABLED": "true",
        "EXTERNAL_AI_ALLOW_CUSTOMER_DATA": "true",
        "EXTERNAL_AI_URL": GROQ_URL, "EXTERNAL_AI_MODEL": "qwen/test",
        "EXTERNAL_AI_API_KEY": SECRET,
        "EXTERNAL_AI_DAILY_LIMIT": "0",
    })


def test_external_request_has_user_agent_and_accept():
    seen = {}

    def opener(request, timeout=None):
        seen["headers"] = {k.lower(): v for k, v in request.header_items()}
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden",
                                     hdrs=None, fp=io.BytesIO(b"blocked"))

    provider = ExternalAIProvider(settings=_settings(), opener=opener)
    analyze_lead("طلب تجريبي", provider=provider)
    assert seen["headers"]["user-agent"] == USER_AGENT
    assert "saudi-business-ai" in seen["headers"]["user-agent"]
    assert seen["headers"]["accept"] == "application/json"


def test_ollama_request_has_user_agent_and_accept():
    seen = {}

    def opener(request, timeout=None):
        seen["headers"] = {k.lower(): v for k, v in request.header_items()}
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden",
                                     hdrs=None, fp=io.BytesIO(b"blocked"))

    provider = OllamaProvider(base_url="http://127.0.0.1:11434",
                              model="qwen3:8b", opener=opener)
    analyze_lead("طلب تجريبي", provider=provider)
    assert seen["headers"]["user-agent"] == USER_AGENT
    assert seen["headers"]["accept"] == "application/json"


def test_403_error_excerpt_sanitized_no_key(caplog):
    body = json.dumps({"error": {"message":
        f"Access denied for key {SECRET} Bearer {SECRET} " + "x" * 300}}).encode()

    def opener(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden",
                                     hdrs=None, fp=io.BytesIO(body))

    provider = ExternalAIProvider(settings=_settings(), opener=opener)
    with caplog.at_level(logging.WARNING, logger="ai_service"):
        result = analyze_lead("النت يفصل", name="اختبار",
                              phone="0500000000", provider=provider)
    assert result["source"] == "fallback_keyword"
    assert result["is_ai"] is False
    reason = result["fallback_reason"]
    assert "403" in reason
    assert "Access denied" in reason
    assert SECRET not in reason
    assert SECRET not in str(result)
    assert SECRET not in caplog.text
    assert "[redacted]" in reason
    # Excerpt capped: whole reason stays short despite 300-char body tail.
    assert len(reason) < 280
