"""Provider-failure diagnostics tests. MOCK transport only."""
import logging
import urllib.error

from ai_service import AISettings, ExternalAIProvider, analyze_lead

SECRET = "sk-test-secret-do-not-leak"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"


def _settings():
    return AISettings.from_env({
        "AI_PROVIDER": "external", "EXTERNAL_AI_ENABLED": "true",
        "EXTERNAL_AI_ALLOW_CUSTOMER_DATA": "true",
        "EXTERNAL_AI_URL": GROQ_URL, "EXTERNAL_AI_MODEL": "qwen/test",
        "EXTERNAL_AI_API_KEY": SECRET,
        "EXTERNAL_AI_DAILY_LIMIT": "0",
    })


def _http_error_opener(code):
    def opener(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url, code, "error", hdrs=None, fp=None)
    return opener


def test_http_404_fallback_reason_safe_and_logged(caplog):
    provider = ExternalAIProvider(settings=_settings(),
                                  opener=_http_error_opener(404))
    with caplog.at_level(logging.WARNING, logger="ai_service"):
        result = analyze_lead("النت يفصل من الصباح", name="اختبار",
                              phone="0500000000", provider=provider)
    assert result["source"] == "fallback_keyword"
    assert result["is_ai"] is False
    assert "404" in result["fallback_reason"]
    assert SECRET not in result["fallback_reason"]
    assert "404" in caplog.text
    assert SECRET not in caplog.text
    assert "0500000000" not in caplog.text


def test_http_401_reason_has_code_not_key():
    provider = ExternalAIProvider(settings=_settings(),
                                  opener=_http_error_opener(401))
    result = analyze_lead("طلب تجريبي", provider=provider)
    assert "401" in result["fallback_reason"]
    assert SECRET not in str(result)
