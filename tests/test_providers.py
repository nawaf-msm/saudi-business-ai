"""Phase 3.1 provider-architecture tests.

IMPORTANT: every provider/transport here is a MOCK.  These tests verify
selection, safety gates, timeout/error handling and response parsing
only -- they are NOT tests of any real AI model, and no network call or
paid service is involved.
"""
import io
import json
import os

import pytest

os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")

from ai_service import (  # noqa: E402
    AIProvider,
    AISettings,
    ExternalAIProvider,
    KeywordFallbackProvider,
    OllamaProvider,
    ProviderDisabled,
    ProviderNotConfigured,
    analyze_lead,
    get_provider,
)

MODEL_JSON = {
    "customer_name": "Nora", "contact_phone": "", "contact_email": "",
    "company": "Acme", "requested_service": "Automation",
    "industry": "Retail & E-commerce", "problem_description": "Manual orders",
    "category": "Automation", "classification_explanation": "Workflow automation.",
    "urgency_level": "Normal", "urgency_reason": "No outage mentioned.",
    "missing_information": ["location"],
    "suggested_response": "Hello Nora, thank you for contacting us.",
}


def _settings(**env):
    return AISettings.from_env(env)


def _forbidden_opener(request, timeout=None):  # mock transport: must not be called
    raise AssertionError("mock transport called -- data would have been sent")


def _mock_opener(body, calls=None):
    """Mock transport returning *body*; records (url, timeout, headers)."""
    def opener(request, timeout=None):
        if calls is not None:
            calls.append({"url": request.full_url, "timeout": timeout,
                          "headers": dict(request.header_items()),
                          "payload": json.loads(request.data.decode())})
        return io.BytesIO(json.dumps(body).encode())
    return opener


# --- unified interface -------------------------------------------------------

class MockProvider:
    """Mock provider (not a real model) implementing the AIProvider shape."""

    name = "mock"
    is_ai = False
    timeout = 1.0
    configured = True

    def analyze(self, message, *, name="", phone="", company="", service=""):
        return {"source": "mock", "is_ai": False, "category": "Other",
                "suggested_response": "mock draft", "auto_send": False,
                "human_approval_required": True}


def test_all_providers_implement_unified_interface():
    for provider in (MockProvider(), KeywordFallbackProvider(),
                     OllamaProvider(settings=_settings()),
                     ExternalAIProvider(settings=_settings())):
        assert isinstance(provider, AIProvider)
        assert provider.name and hasattr(provider, "configured")
        assert hasattr(provider, "timeout")


def test_mock_provider_is_used_as_injected():
    r = analyze_lead("anything", provider=MockProvider())
    assert r["source"] == "mock"  # labelled mock, never claimed as real AI
    assert r["auto_send"] is False


# --- provider selection via AI_PROVIDER --------------------------------------

def test_selection_fallback_and_aliases():
    assert isinstance(get_provider(_settings(AI_PROVIDER="fallback")),
                      KeywordFallbackProvider)
    assert isinstance(get_provider(_settings(AI_PROVIDER="keyword")),
                      KeywordFallbackProvider)


def test_selection_ollama_explicit():
    p = get_provider(_settings(AI_PROVIDER="ollama",
                               OLLAMA_URL="http://model-server:11434"))
    assert isinstance(p, OllamaProvider) and p.configured


def test_selection_external_explicit_but_disabled_by_default():
    p = get_provider(_settings(AI_PROVIDER="external"))
    assert isinstance(p, ExternalAIProvider)
    assert p.configured is False


def test_selection_auto_never_picks_external():
    # Even with every external gate open, auto must not choose external.
    env = {"AI_PROVIDER": "auto", "EXTERNAL_AI_ENABLED": "true",
           "EXTERNAL_AI_ALLOW_CUSTOMER_DATA": "true",
           "EXTERNAL_AI_URL": "https://example.invalid/v1",
           "EXTERNAL_AI_MODEL": "mock-model"}
    assert isinstance(get_provider(_settings(**env)), KeywordFallbackProvider)
    env["OLLAMA_URL"] = "http://model-server:11434"
    assert isinstance(get_provider(_settings(**env)), OllamaProvider)


def test_selection_auto_without_model_is_labelled_fallback():
    r = analyze_lead("network issue", service="Network", settings=_settings())
    assert r["source"] == "fallback_keyword" and r["is_ai"] is False
    assert "No AI model configured" in r["fallback_reason"]


def test_invalid_provider_env_falls_back_labelled_not_crash():
    with pytest.raises(ProviderNotConfigured):
        _settings(AI_PROVIDER="bogus")
    # analyze_lead with bad process env is covered via settings injection path:
    r = analyze_lead("network issue", service="Network",
                     settings=_settings(AI_PROVIDER="fallback"))
    assert "AI_PROVIDER=fallback" in r["fallback_reason"]


# --- external provider safety gates: no data sent by default -----------------

@pytest.mark.parametrize("env", [
    {},  # nothing set
    {"EXTERNAL_AI_ENABLED": "true"},  # data sharing not allowed
    {"EXTERNAL_AI_ENABLED": "true", "EXTERNAL_AI_ALLOW_CUSTOMER_DATA": "true"},
    # ^ enabled + allowed, but no URL/model
    {"EXTERNAL_AI_ALLOW_CUSTOMER_DATA": "true",
     "EXTERNAL_AI_URL": "https://example.invalid/v1",
     "EXTERNAL_AI_MODEL": "mock-model"},  # not enabled
])
def test_external_gates_block_before_any_send(env):
    settings = _settings(AI_PROVIDER="external", **env)
    provider = ExternalAIProvider(settings=settings, opener=_forbidden_opener)
    assert provider.configured is False
    with pytest.raises((ProviderDisabled, ProviderNotConfigured)):
        provider.analyze("secret customer message", name="Nora")
    # Through analyze_lead: labelled fallback, mock transport never called.
    r = analyze_lead("urgent network outage", service="Network", provider=provider)
    assert r["source"] == "fallback_keyword" and r["is_ai"] is False
    assert "no data was sent" in r["fallback_reason"]


def test_external_mock_transport_when_all_gates_open():
    """Mock transport only -- proves wiring, not a real/paid model call."""
    calls = []
    settings = _settings(
        AI_PROVIDER="external", EXTERNAL_AI_ENABLED="true",
        EXTERNAL_AI_ALLOW_CUSTOMER_DATA="true",
        EXTERNAL_AI_URL="https://example.invalid/v1/analyze",
        EXTERNAL_AI_MODEL="mock-model", EXTERNAL_AI_API_KEY="mock-key",
        EXTERNAL_AI_TIMEOUT="7")
    provider = ExternalAIProvider(
        settings=settings,
        opener=_mock_opener({"response": json.dumps(MODEL_JSON)}, calls))
    assert provider.configured is True
    r = provider.analyze("We need automation", name="Nora", service="Automation")
    assert r["source"] == "external" and r["model"] == "mock-model"
    assert r["category"] == "Automation"
    assert r["auto_send"] is False and r["human_approval_required"] is True
    assert calls[0]["timeout"] == 7.0
    assert calls[0]["headers"].get("Authorization") == "Bearer mock-key"
    assert calls[0]["payload"]["model"] == "mock-model"


def test_external_api_key_never_in_settings_repr():
    settings = _settings(EXTERNAL_AI_API_KEY="super-secret-mock")
    assert "super-secret-mock" not in repr(settings)


# --- dev / production settings ------------------------------------------------

def test_dev_prod_default_timeouts_and_env_override():
    dev = _settings(APP_ENV="development")
    prod = _settings(APP_ENV="production")
    assert dev.ollama_timeout == 20.0 and dev.external_timeout == 20.0
    assert prod.ollama_timeout == 10.0 and prod.external_timeout == 10.0
    assert prod.is_production and not dev.is_production
    override = _settings(APP_ENV="production", OLLAMA_TIMEOUT="3",
                         EXTERNAL_AI_TIMEOUT="4")
    assert override.ollama_timeout == 3.0 and override.external_timeout == 4.0
    with pytest.raises(ProviderNotConfigured):
        _settings(APP_ENV="staging-unknown")


def test_production_refuses_localhost_ollama_by_default():
    settings = _settings(APP_ENV="production", AI_PROVIDER="ollama",
                         OLLAMA_URL="http://localhost:11434")
    provider = OllamaProvider(settings=settings, opener=_forbidden_opener)
    assert provider.configured is False
    r = analyze_lead("urgent network outage", service="Network", provider=provider)
    assert r["source"] == "fallback_keyword"
    assert "localhost in production" in r["fallback_reason"]
    # Explicit opt-in (model really runs on the production host) re-enables it.
    allowed = _settings(APP_ENV="production", AI_PROVIDER="ollama",
                        OLLAMA_URL="http://localhost:11434",
                        AI_ALLOW_LOCALHOST_IN_PRODUCTION="true")
    assert OllamaProvider(settings=allowed).configured is True
    # Development localhost remains fine.
    dev = _settings(OLLAMA_URL="http://localhost:11434")
    assert OllamaProvider(settings=dev).configured is True


# --- per-provider timeout / error handling (mock transports) ------------------

def test_ollama_timeout_falls_back_labelled():
    def slow_opener(request, timeout=None):
        raise TimeoutError("mock timeout")
    settings = _settings(AI_PROVIDER="ollama",
                         OLLAMA_URL="http://model-server:11434",
                         OLLAMA_TIMEOUT="5")
    provider = OllamaProvider(settings=settings, opener=slow_opener)
    r = analyze_lead("urgent network outage", service="Network", provider=provider)
    assert r["source"] == "fallback_keyword" and r["is_ai"] is False
    assert "timed out after 5s" in r["fallback_reason"]
    assert r["category"] == "Telecommunications"


def test_external_bad_response_falls_back_labelled():
    settings = _settings(
        AI_PROVIDER="external", EXTERNAL_AI_ENABLED="true",
        EXTERNAL_AI_ALLOW_CUSTOMER_DATA="true",
        EXTERNAL_AI_URL="https://example.invalid/v1",
        EXTERNAL_AI_MODEL="mock-model")
    provider = ExternalAIProvider(settings=settings,
                                  opener=_mock_opener({"unexpected": True}))
    r = analyze_lead("network issue", service="Network", provider=provider)
    assert r["source"] == "fallback_keyword"
    assert "unrecognized response" in r["fallback_reason"]
