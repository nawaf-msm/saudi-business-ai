"""Groq (OpenAI chat-completions) adapter tests.

MOCK transport only -- no network, no real model, no real key.
"""
import io
import json
import os

import pytest

os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")

from ai_service import AISettings, ExternalAIProvider, ProviderDisabled  # noqa: E402

MODEL_JSON = {
    "customer_name": "Nora", "contact_phone": "", "contact_email": "",
    "company": "Acme", "requested_service": "تركيب كاميرات",
    "industry": "Logistics", "problem_description": "تركيب 25 كاميرا لمستودع",
    "category": "Security & Surveillance",
    "classification_explanation": "كاميرات مراقبة.",
    "urgency_level": "Normal", "urgency_reason": "لا توقف.",
    "missing_information": ["industry", "location"],
    "tasks": [{"category": "Security & Surveillance",
               "description": "تركيب كاميرات", "urgency": "Normal"}],
    "suggested_response": "السلام عليكم، سيتم تحويل طلبكم للفريق المختص لمراجعته، وسنتواصل معكم عند توفر التحديث.",
}

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
SECRET = "gsk-test-secret-do-not-leak"


def _env(**over):
    env = {"AI_PROVIDER": "external", "EXTERNAL_AI_ENABLED": "true",
           "EXTERNAL_AI_ALLOW_CUSTOMER_DATA": "true",
           "EXTERNAL_AI_URL": GROQ_URL, "EXTERNAL_AI_MODEL": "qwen/qwen3-32b",
           "EXTERNAL_AI_API_KEY": SECRET}
    env.update(over)
    return AISettings.from_env(env)


def _opener(body, calls):
    def opener(request, timeout=None):
        calls.append({"url": request.full_url, "timeout": timeout,
                      "headers": dict(request.header_items()),
                      "payload": json.loads(request.data.decode())})
        return io.BytesIO(json.dumps(body).encode())
    return opener


def _choices_body():
    return {"choices": [{"message": {"role": "assistant",
                                     "content": json.dumps(MODEL_JSON, ensure_ascii=False)}}]}


def test_groq_payload_openai_shape_and_choices_parsing():
    calls = []
    provider = ExternalAIProvider(settings=_env(), opener=_opener(_choices_body(), calls))
    result = provider.analyze("أبي تركيب 25 كاميرا مراقبة لمستودع",
                              name="Nora", phone="0500000000", company="Acme")
    assert len(calls) == 1
    payload = calls[0]["payload"]
    assert payload["model"] == "qwen/qwen3-32b"
    assert payload["messages"][0]["role"] == "user"
    assert "كاميرا" in payload["messages"][0]["content"]
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["temperature"] == 0.2
    assert "input" not in payload
    headers = {k.lower(): v for k, v in calls[0]["headers"].items()}
    assert headers["authorization"] == f"Bearer {SECRET}"
    # choices[0].message.content parsed; honest source label
    assert result["source"] == "groq"
    assert result["is_ai"] is True
    assert result["model"] == "qwen/qwen3-32b"
    assert result["category"] == "Security & Surveillance"
    assert "industry" not in result["extracted_information"]["missing_information"]
    assert result["auto_send"] is False
    assert SECRET not in json.dumps(result)


def test_generic_url_keeps_old_payload_and_external_source():
    calls = []
    settings = _env(EXTERNAL_AI_URL="https://example.invalid/analyze")
    provider = ExternalAIProvider(settings=settings,
                                  opener=_opener({"response": json.dumps(MODEL_JSON)}, calls))
    result = provider.analyze("hello", name="Nora", phone="0500000000")
    assert calls[0]["payload"]["response_format"] == "json"
    assert "input" in calls[0]["payload"] and "messages" not in calls[0]["payload"]
    assert result["source"] == "external"


def test_chat_completions_url_non_groq_uses_openai_shape():
    calls = []
    settings = _env(EXTERNAL_AI_URL="https://api.openai.com/v1/chat/completions")
    provider = ExternalAIProvider(settings=settings, opener=_opener(_choices_body(), calls))
    result = provider.analyze("hello", name="Nora", phone="0500000000")
    assert "messages" in calls[0]["payload"]
    assert result["source"] == "external"


@pytest.mark.parametrize("over", [
    {"EXTERNAL_AI_ENABLED": "false"},
    {"EXTERNAL_AI_ALLOW_CUSTOMER_DATA": "false"},
    {"EXTERNAL_AI_URL": ""},
    {"EXTERNAL_AI_MODEL": ""},
])
def test_groq_gates_still_block_sending(over):
    def forbidden(request, timeout=None):
        raise AssertionError("transport called while a gate was closed")
    provider = ExternalAIProvider(settings=_env(**over), opener=forbidden)
    with pytest.raises(Exception) as exc:
        provider.analyze("طلب عميل", name="Nora", phone="0500000000")
    assert SECRET not in str(exc.value)


def test_groq_error_does_not_leak_key():
    def boom(request, timeout=None):
        raise TimeoutError("slow")
    provider = ExternalAIProvider(settings=_env(), opener=boom)
    with pytest.raises(Exception) as exc:
        provider.analyze("طلب", name="Nora", phone="0500000000")
    assert SECRET not in str(exc.value)
    assert SECRET not in repr(provider.settings)
