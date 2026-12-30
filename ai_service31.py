"""Smart Lead analysis service for Saudi Business AI (Phase 3 / 3.1).

Provider abstraction
--------------------
* ``OllamaProvider`` -- talks to a *real* local language model served by
  Ollama.  It is used only when ``OLLAMA_URL`` is set in the environment
  (model name from ``OLLAMA_MODEL``, default ``llama3.1``).  Running Ollama
  locally costs nothing beyond the user's own hardware; no paid API is
  assumed or called.
* ``ExternalAIProvider`` -- a generic external-model adapter, DISABLED by
  default.  It sends nothing unless ALL explicit opt-ins are set
  (``AI_PROVIDER=external``, ``EXTERNAL_AI_ENABLED=true`` and
  ``EXTERNAL_AI_ALLOW_CUSTOMER_DATA=true``, plus URL/model).  No paid
  service is activated by this code on its own.
* ``KeywordFallbackProvider`` -- the previous keyword classification.
  It is used when no model is configured, or when the model call fails.
  Its results are always clearly labelled ``source="fallback_keyword"``
  and ``is_ai=False`` so fallback output is never presented as AI output.

Nothing in this module sends messages to customers.  It only produces a
draft response that a human must approve before any sending.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Protocol, runtime_checkable

CATEGORIES = ("Telecommunications", "Maintenance", "Construction", "Automation", "Other")
URGENCY_LEVELS = ("High", "Normal", "Low")

# --------------------------------------------------------------------------
# Language detection
# --------------------------------------------------------------------------

def detect_language(text: str) -> str:
    """Return 'ar', 'zh' or 'en' based on the dominant script in *text*."""
    text = text or ""
    arabic = len(re.findall(r"[؀-ۿ]", text))
    chinese = len(re.findall(r"[一-鿿]", text))
    if chinese and chinese >= arabic:
        return "zh"
    if arabic:
        return "ar"
    return "en"


# --------------------------------------------------------------------------
# Deterministic extraction helpers (also used to enrich model output)
# --------------------------------------------------------------------------

_PHONE_RE = re.compile(r"(?:\+?966|0)?5\d{8}|\+\d[\d\s-]{7,}\d")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_NAME_PATTERNS = [
    re.compile(r"اسمي\s+([^\n،,.]{2,40})"),
    re.compile(r"my name is\s+([A-Za-z][A-Za-z .'-]{1,40})", re.I),
    re.compile(r"我叫\s*([^\n，。,]{1,20})"),
    re.compile(r"我是\s*([^\n，。,]{1,20})"),
]
_COMPANY_PATTERNS = [
    re.compile(r"شركة\s+([^\n،,.]{2,40})"),
    re.compile(r"(?:from|at)\s+([A-Z][\w&.'-]*(?:\s+[A-Z][\w&.'-]*){0,3})\s+(?:company|group|holding)", re.I),
    re.compile(r"来自\s*([^\n，。,]{2,30}公司)"),
]

_INDUSTRY_KEYWORDS = {
    "Telecommunications": ["telecom", "network", "fiber", "fibre", "اتصالات", "شبكة", "ألياف", "通信", "网络", "光纤"],
    "Engineering & Construction": ["construction", "contracting", "engineering", "مقاولات", "هندسة", "إنشاء", "施工", "建筑", "工程"],
    "Facilities & Maintenance": ["maintenance", "facility", "facilities", "صيانة", "مرافق", "维修", "维护"],
    "Healthcare": ["hospital", "clinic", "health", "مستشفى", "عيادة", "صحي", "医院", "诊所"],
    "Retail & E-commerce": ["store", "shop", "retail", "e-commerce", "متجر", "تجزئة", "商店", "零售"],
    "Logistics": ["logistics", "shipping", "warehouse", "لوجست", "شحن", "مستودع", "物流", "仓储"],
    "Education": ["school", "university", "education", "مدرسة", "جامعة", "تعليم", "学校", "大学"],
}

_CATEGORY_KEYWORDS = {
    "Telecommunications": ["fiber", "fibre", "ftth", "internet", "network", "router", "5g", "telecom",
                            "شبكة", "اتصالات", "ألياف", "فايبر", "إنترنت", "راوتر", "برج",
                            "网络", "通信", "光纤", "路由器", "互联网"],
    "Maintenance": ["maintenance", "repair", "fix", "صيانة", "عطل", "بلاغ", "إصلاح", "维修", "故障", "维护"],
    "Construction": ["contract", "construction", "install", "مقاولات", "مشروع", "تنفيذ", "تمديد", "تركيب",
                     "施工", "建筑", "安装", "工程"],
    "Automation": ["automation", "ai agent", "chatbot", "workflow", "أتمتة", "ذكاء اصطناعي", "وكيل ذكي",
                   "自动化", "人工智能", "智能体"],
}

_URGENT_WORDS = ["urgent", "asap", "outage", "down", "emergency", "immediately", "critical",
                 "عاجل", "طارئ", "انقطاع", "متوقف", "توقف", "فوراً", "فورا",
                 "紧急", "停机", "中断", "立即", "故障停机"]
_LOW_WORDS = ["whenever", "no rush", "later", "next month", "inquiry only",
              "بدون عجلة", "لاحقاً", "لاحقا", "استفسار فقط", "不急", "以后", "只是咨询"]
_LOCATION_WORDS = ["riyadh", "jeddah", "khobar", "dammam", "الرياض", "جدة", "الخبر", "الدمام",
                   "الشرقية", "أبها", "ينبع", "حي ", "مدينة", "利雅得", "吉达", "地址", "location"]


def _first_match(patterns, text):
    for pattern in patterns:
        m = pattern.search(text or "")
        if m:
            return m.group(1).strip(" .،,")
    return ""


def extract_information(message: str, name: str = "", phone: str = "",
                        company: str = "", service: str = "") -> dict[str, Any]:
    text = f"{service} {message}".strip()
    lower = text.lower()
    email_match = _EMAIL_RE.search(text)
    phone_match = _PHONE_RE.search(text)
    industry = "General Business"
    for label, keywords in _INDUSTRY_KEYWORDS.items():
        if any(k in lower for k in keywords):
            industry = label
            break
    customer_name = (name or "").strip() or _first_match(_NAME_PATTERNS, message)
    contact_phone = (phone or "").strip() or (phone_match.group(0).strip() if phone_match else "")
    contact_email = email_match.group(0) if email_match else ""
    company_name = (company or "").strip() or _first_match(_COMPANY_PATTERNS, message)

    missing: list[str] = []
    if not customer_name:
        missing.append("customer_name")
    if not contact_phone and not contact_email:
        missing.append("contact_information")
    if not company_name:
        missing.append("company")
    if not any(w in lower for w in _LOCATION_WORDS):
        missing.append("location")
    if len((message or "").strip()) < 15:
        missing.append("problem_details")

    return {
        "customer_name": customer_name,
        "contact_information": {"phone": contact_phone, "email": contact_email},
        "company": company_name,
        "requested_service": (service or "").strip(),
        "industry": industry,
        "problem_description": (message or "").strip() or (service or "").strip(),
        "missing_information": missing,
    }


def _urgency(text: str) -> tuple[str, str]:
    lower = (text or "").lower()
    hits = [w for w in _URGENT_WORDS if w in lower]
    if hits:
        return "High", hits[0]
    hits = [w for w in _LOW_WORDS if w in lower]
    if hits:
        return "Low", hits[0]
    return "Normal", ""


_TEXT = {
    "ar": {
        "cat_expl": "صُنّف الطلب ضمن {category} لوجود مؤشرات مرتبطة بهذا المجال في نص الطلب: {hits}.",
        "cat_expl_none": "لم تظهر مؤشرات كافية لتصنيف أدق، فصُنّف الطلب ضمن {category} لمراجعته يدوياً.",
        "urg_high": "أولوية عالية لأن الطلب يتضمن مؤشر عجلة: «{hit}».",
        "urg_low": "أولوية منخفضة لأن العميل أشار إلى عدم العجلة: «{hit}».",
        "urg_normal": "أولوية عادية: لا توجد مؤشرات عجلة أو توقف في الطلب.",
        "draft": ("السلام عليكم {name}،\nنشكركم على تواصلكم معنا.\n"
                  "استلمنا طلبكم بخصوص: {service}. {urgency_line}\n"
                  "{missing_line}مع التحية،\nفريق Saudi Business AI"),
        "draft_urgent": "ونظراً لأولوية طلبكم، سيعمل فريقنا على مراجعته بشكل عاجل.",
        "draft_normal": "سيقوم فريقنا بمراجعة طلبكم والتواصل معكم بالتحديثات.",
        "draft_missing": "ولخدمتكم بشكل أفضل، نرجو تزويدنا بما يلي: {missing}.\n",
        "missing_labels": {"customer_name": "الاسم", "contact_information": "وسيلة التواصل",
                           "company": "اسم الشركة", "location": "المدينة أو الموقع",
                           "problem_details": "تفاصيل إضافية عن المشكلة"},
        "fallback_note": "تصنيف تقليدي بالكلمات المفتاحية (بديل احتياطي، ليس ذكاءً اصطناعياً).",
    },
    "en": {
        "cat_expl": "Classified as {category} because the request contains related indicators: {hits}.",
        "cat_expl_none": "No strong indicators were found, so the request was classified as {category} for manual review.",
        "urg_high": "High urgency because the request contains an urgency indicator: \"{hit}\".",
        "urg_low": "Low urgency because the customer indicated there is no rush: \"{hit}\".",
        "urg_normal": "Normal urgency: no outage or urgency indicators in the request.",
        "draft": ("Hello {name},\nThank you for contacting us.\n"
                  "We received your request regarding: {service}. {urgency_line}\n"
                  "{missing_line}Best regards,\nSaudi Business AI Team"),
        "draft_urgent": "Given its priority, our team will review it urgently.",
        "draft_normal": "Our team will review your request and contact you with updates.",
        "draft_missing": "To serve you better, please share: {missing}.\n",
        "missing_labels": {"customer_name": "your name", "contact_information": "contact details",
                           "company": "company name", "location": "city or location",
                           "problem_details": "more details about the problem"},
        "fallback_note": "Keyword-based fallback classification (not AI).",
    },
    "zh": {
        "cat_expl": "该请求被归类为 {category}，因为请求中包含相关指标：{hits}。",
        "cat_expl_none": "未发现足够强的指标，因此该请求被归类为 {category}，以便人工审核。",
        "urg_high": "紧急程度高，因为请求中包含紧急指标：“{hit}”。",
        "urg_low": "紧急程度低，因为客户表示不急：“{hit}”。",
        "urg_normal": "紧急程度正常：请求中没有中断或紧急指标。",
        "draft": ("您好 {name}，\n感谢您与我们联系。\n"
                  "我们已收到您关于“{service}”的请求。{urgency_line}\n"
                  "{missing_line}此致，\nSaudi Business AI 团队"),
        "draft_urgent": "鉴于其优先级，我们的团队将紧急处理。",
        "draft_normal": "我们的团队将审核您的请求并与您联系告知进展。",
        "draft_missing": "为更好地为您服务，请提供：{missing}。\n",
        "missing_labels": {"customer_name": "您的姓名", "contact_information": "联系方式",
                           "company": "公司名称", "location": "城市或地点",
                           "problem_details": "问题的更多细节"},
        "fallback_note": "基于关键词的备用分类（非人工智能）。",
    },
}


def _draft(language: str, extracted: dict, urgency: str) -> str:
    t = _TEXT[language]
    missing = extracted.get("missing_information") or []
    missing_line = ""
    if missing:
        labels = [t["missing_labels"].get(m, m) for m in missing]
        missing_line = t["draft_missing"].format(missing="، ".join(labels) if language == "ar" else ", ".join(labels))
    return t["draft"].format(
        name=extracted.get("customer_name") or ("عميلنا العزيز" if language == "ar" else "there" if language == "en" else "客户"),
        service=extracted.get("requested_service") or extracted.get("problem_description") or "-",
        urgency_line=t["draft_urgent"] if urgency == "High" else t["draft_normal"],
        missing_line=missing_line,
    )


def _result(*, language, source, is_ai, model, extracted, category, cat_expl,
            urgency, urgency_reason, suggested_response, fallback_reason=None):
    extracted = dict(extracted)
    extracted["urgency_level"] = urgency
    return {
        "language": language,
        "source": source,               # "ollama" or "fallback_keyword"
        "is_ai": is_ai,                 # False for keyword fallback -- never fake AI
        "model": model,
        "fallback_reason": fallback_reason,
        "extracted_information": extracted,
        "classification": {"category": category, "explanation": cat_expl},
        "category": category,
        "urgency": {"level": urgency, "reason": urgency_reason},
        "priority": "High" if urgency == "High" else "Normal",
        "suggested_response": suggested_response,
        "human_approval_required": True,
        "auto_send": False,
    }


# --------------------------------------------------------------------------
# Providers
# --------------------------------------------------------------------------

class ProviderError(RuntimeError):
    """Base class for provider failures (messages never contain secrets)."""


class ProviderNotConfigured(ProviderError):
    """The selected provider is missing required configuration."""


class ProviderDisabled(ProviderError):
    """The selected provider is disabled by an explicit safety gate."""


class ProviderTimeout(ProviderError):
    """The provider did not answer within its configured timeout."""


class ProviderResponseError(ProviderError):
    """The provider answered, but not with a usable JSON object."""


def _env_bool(env: Mapping[str, str], key: str, default: bool = False) -> bool:
    raw = env.get(key)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_float(env: Mapping[str, str], key: str, default: float) -> float:
    raw = env.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ProviderNotConfigured(f"{key} must be a number of seconds")
    if value <= 0:
        raise ProviderNotConfigured(f"{key} must be greater than zero")
    return value


_PROVIDER_ALIASES = {
    "": "auto", "auto": "auto",
    "ollama": "ollama", "local": "ollama",
    "external": "external",
    "fallback": "fallback", "keyword": "fallback",
    "none": "fallback", "off": "fallback",
}


@dataclass(frozen=True)
class AISettings:
    """Environment-driven AI configuration (Phase 3.1).

    Selection: ``AI_PROVIDER`` = auto (default) | ollama | external |
    fallback.  ``auto`` uses Ollama only when ``OLLAMA_URL`` is set and
    NEVER selects the external provider implicitly.

    Environment: ``APP_ENV`` = development (default) | production.
    Production uses shorter default timeouts and refuses a localhost
    Ollama URL (a developer machine is not a production model server)
    unless ``AI_ALLOW_LOCALHOST_IN_PRODUCTION=true`` is set explicitly.

    External provider gates (all required, all off by default):
    ``EXTERNAL_AI_ENABLED``, ``EXTERNAL_AI_ALLOW_CUSTOMER_DATA``,
    ``EXTERNAL_AI_URL`` and ``EXTERNAL_AI_MODEL``.  Until every gate is
    open, no customer data leaves this process.
    """

    app_env: str = "development"
    provider: str = "auto"
    ollama_url: str = ""
    ollama_model: str = "llama3.1"
    ollama_timeout: float = 20.0
    external_enabled: bool = False
    external_allow_customer_data: bool = False
    external_url: str = ""
    external_model: str = ""
    external_api_key: str = field(default="", repr=False)  # never logged
    external_timeout: float = 20.0
    allow_localhost_in_production: bool = False

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "AISettings":
        env = os.environ if env is None else env
        raw_env = (env.get("APP_ENV") or "development").strip().lower()
        if raw_env in ("prod", "production"):
            app_env = "production"
        elif raw_env in ("dev", "development", "test", "testing", "local"):
            app_env = "development"
        else:
            raise ProviderNotConfigured(
                "APP_ENV must be 'development' or 'production'")
        raw_provider = (env.get("AI_PROVIDER") or "auto").strip().lower()
        if raw_provider not in _PROVIDER_ALIASES:
            raise ProviderNotConfigured(
                "AI_PROVIDER must be one of: auto, ollama, external, fallback")
        default_timeout = 10.0 if app_env == "production" else 20.0
        return cls(
            app_env=app_env,
            provider=_PROVIDER_ALIASES[raw_provider],
            ollama_url=(env.get("OLLAMA_URL") or "").strip(),
            ollama_model=(env.get("OLLAMA_MODEL") or "llama3.1").strip(),
            ollama_timeout=_env_float(env, "OLLAMA_TIMEOUT", default_timeout),
            external_enabled=_env_bool(env, "EXTERNAL_AI_ENABLED"),
            external_allow_customer_data=_env_bool(
                env, "EXTERNAL_AI_ALLOW_CUSTOMER_DATA"),
            external_url=(env.get("EXTERNAL_AI_URL") or "").strip(),
            external_model=(env.get("EXTERNAL_AI_MODEL") or "").strip(),
            external_api_key=(env.get("EXTERNAL_AI_API_KEY") or "").strip(),
            external_timeout=_env_float(env, "EXTERNAL_AI_TIMEOUT", default_timeout),
            allow_localhost_in_production=_env_bool(
                env, "AI_ALLOW_LOCALHOST_IN_PRODUCTION"),
        )


def _is_localhost_url(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1", "0.0.0.0")


@runtime_checkable
class AIProvider(Protocol):
    """Unified interface every lead-analysis provider implements."""

    name: str
    is_ai: bool
    timeout: Optional[float]

    @property
    def configured(self) -> bool:
        ...

    def analyze(self, message: str, *, name: str = "", phone: str = "",
                company: str = "", service: str = "") -> dict[str, Any]:
        ...


# Backwards-compatible alias (Phase 3 name).
LeadAIProvider = AIProvider


def _build_prompt(message: str, *, name: str, phone: str, company: str,
                  service: str, language: str) -> str:
    return (
        "You are a lead-analysis assistant for a Saudi business services company. "
        "Analyze the customer request and reply with ONLY a JSON object (no markdown) "
        "with exactly these keys: customer_name (string), contact_phone (string), "
        "contact_email (string), company (string), requested_service (string), "
        "industry (string), problem_description (string), "
        f"category (one of {list(CATEGORIES)}), classification_explanation (string), "
        "urgency_level (one of High, Normal, Low), urgency_reason (string), "
        "missing_information (array of short codes such as location, company, "
        "contact_information, problem_details), suggested_response (string). "
        "Write classification_explanation, urgency_reason and suggested_response in the "
        f"customer's language (detected: {language}; ar=Arabic, en=English, zh=Simplified Chinese). "
        "Never invent customer data: leave unknown fields empty and list them in "
        "missing_information. "
        "The suggested_response is a professional draft reply only; it will be approved by a human.\n\n"
        f"Known fields: name={name!r}, phone={phone!r}, company={company!r}, service={service!r}\n"
        f"Customer message: {message!r}"
    )


def _parse_model_json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        parsed = raw
    elif isinstance(raw, str):
        try:
            parsed = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
        except (ValueError, json.JSONDecodeError) as exc:
            raise ProviderResponseError("Model did not return valid JSON") from exc
    else:
        raise ProviderResponseError("Model did not return a JSON object")
    if not isinstance(parsed, dict):
        raise ProviderResponseError("Model did not return a JSON object")
    return parsed


def _result_from_parsed(parsed: dict[str, Any], *, source: str, model: Optional[str],
                        message: str, name: str, phone: str, company: str,
                        service: str, language: str) -> dict[str, Any]:
    # Enrich/validate with deterministic extraction; never trust blindly.
    extracted = extract_information(message, name=name, phone=phone, company=company, service=service)
    for key in ("customer_name", "company", "requested_service", "industry", "problem_description"):
        if isinstance(parsed.get(key), str) and parsed[key].strip():
            extracted[key] = parsed[key].strip()
    contact = extracted["contact_information"]
    if isinstance(parsed.get("contact_phone"), str) and parsed["contact_phone"].strip():
        contact["phone"] = parsed["contact_phone"].strip()
    if isinstance(parsed.get("contact_email"), str) and parsed["contact_email"].strip():
        contact["email"] = parsed["contact_email"].strip()
    if isinstance(parsed.get("missing_information"), list):
        extracted["missing_information"] = [str(m) for m in parsed["missing_information"]]

    category = parsed.get("category") if parsed.get("category") in CATEGORIES else "Other"
    urgency = parsed.get("urgency_level") if parsed.get("urgency_level") in URGENCY_LEVELS else "Normal"
    suggested = parsed.get("suggested_response")
    if not isinstance(suggested, str) or not suggested.strip():
        suggested = _draft(language, extracted, urgency)
    return _result(
        language=language, source=source, is_ai=True, model=model,
        extracted=extracted, category=category,
        cat_expl=str(parsed.get("classification_explanation") or ""),
        urgency=urgency, urgency_reason=str(parsed.get("urgency_reason") or ""),
        suggested_response=suggested.strip(),
    )


def _call_json(opener: Callable[..., Any], request: urllib.request.Request,
               timeout: float, provider_name: str) -> Any:
    """POST via *opener* with per-provider timeout/error handling.

    Error messages contain only the provider name and exception type --
    never URLs with credentials, API keys, or customer data.
    """
    try:
        with opener(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except (TimeoutError, urllib.error.URLError) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(exc, TimeoutError) or isinstance(reason, TimeoutError):
            raise ProviderTimeout(
                f"{provider_name} provider timed out after {timeout:g}s") from exc
        raise ProviderError(
            f"{provider_name} provider unreachable ({type(exc).__name__})") from exc
    except (ValueError, UnicodeDecodeError) as exc:
        raise ProviderResponseError(
            f"{provider_name} provider returned an unreadable response") from exc


class KeywordFallbackProvider:
    """Previous keyword classification, clearly labelled as fallback."""

    name = "fallback_keyword"
    is_ai = False
    timeout: Optional[float] = None

    @property
    def configured(self) -> bool:
        return True

    def analyze(self, message: str, *, name: str = "", phone: str = "",
                company: str = "", service: str = "", fallback_reason: Optional[str] = None) -> dict[str, Any]:
        language = detect_language(f"{service} {message}")
        t = _TEXT[language]
        extracted = extract_information(message, name=name, phone=phone, company=company, service=service)
        lower = f"{service} {message}".lower()
        category, hits = "Other", []
        for label, keywords in _CATEGORY_KEYWORDS.items():
            hits = [k for k in keywords if k in lower]
            if hits:
                category = label
                break
        if hits:
            cat_expl = t["cat_expl"].format(category=category, hits=", ".join(hits[:3]))
        else:
            cat_expl = t["cat_expl_none"].format(category=category)
        cat_expl = f"{cat_expl} {t['fallback_note']}"
        urgency, hit = _urgency(f"{service} {message}")
        reason = (t["urg_high"].format(hit=hit) if urgency == "High"
                  else t["urg_low"].format(hit=hit) if urgency == "Low"
                  else t["urg_normal"])
        return _result(language=language, source="fallback_keyword", is_ai=False, model=None,
                       extracted=extracted, category=category, cat_expl=cat_expl,
                       urgency=urgency, urgency_reason=reason,
                       suggested_response=_draft(language, extracted, urgency),
                       fallback_reason=fallback_reason)


class OllamaProvider:
    """Real local LLM via Ollama's HTTP API. Zero cost (local hardware)."""

    name = "ollama"
    is_ai = True

    def __init__(self, base_url: Optional[str] = None, model: Optional[str] = None,
                 timeout: Optional[float] = None,
                 opener: Optional[Callable[..., Any]] = None,
                 settings: Optional[AISettings] = None):
        settings = settings or AISettings.from_env()
        self.settings = settings
        self.base_url = (base_url if base_url is not None else settings.ollama_url).rstrip("/")
        self.model = model or settings.ollama_model
        self.timeout = timeout if timeout is not None else settings.ollama_timeout
        self._opener = opener or urllib.request.urlopen

    @property
    def configured(self) -> bool:
        if not self.base_url:
            return False
        if (self.settings.is_production
                and _is_localhost_url(self.base_url)
                and not self.settings.allow_localhost_in_production):
            return False
        return True

    def _endpoint(self) -> str:
        if self.base_url.endswith("/api/generate"):
            return self.base_url
        return f"{self.base_url}/api/generate"

    def analyze(self, message: str, *, name: str = "", phone: str = "",
                company: str = "", service: str = "") -> dict[str, Any]:
        if not self.base_url:
            raise ProviderNotConfigured("OLLAMA_URL is not configured")
        if not self.configured:
            raise ProviderNotConfigured(
                "OLLAMA_URL points to localhost in production; use a reachable "
                "model server or set AI_ALLOW_LOCALHOST_IN_PRODUCTION=true")
        language = detect_language(f"{service} {message}")
        prompt = _build_prompt(message, name=name, phone=phone, company=company,
                               service=service, language=language)
        payload = json.dumps({"model": self.model, "prompt": prompt, "stream": False,
                              "format": "json"}).encode("utf-8")
        request = urllib.request.Request(self._endpoint(), data=payload,
                                         headers={"Content-Type": "application/json"}, method="POST")
        data = _call_json(self._opener, request, self.timeout, self.name)
        parsed = _parse_model_json(data.get("response", "") if isinstance(data, dict) else data)
        return _result_from_parsed(parsed, source="ollama", model=self.model,
                                   message=message, name=name, phone=phone,
                                   company=company, service=service, language=language)


class ExternalAIProvider:
    """Generic external-model adapter -- DISABLED by default.

    Connectable later to any HTTP JSON model endpoint, but it sends
    NOTHING (in particular no customer data) unless every gate is open:
    ``EXTERNAL_AI_ENABLED=true``, ``EXTERNAL_AI_ALLOW_CUSTOMER_DATA=true``,
    ``EXTERNAL_AI_URL`` and ``EXTERNAL_AI_MODEL`` set, and the provider
    selected via ``AI_PROVIDER=external``.  No paid service is assumed
    or activated by this class.
    """

    name = "external"
    is_ai = True

    def __init__(self, base_url: Optional[str] = None, model: Optional[str] = None,
                 timeout: Optional[float] = None,
                 opener: Optional[Callable[..., Any]] = None,
                 settings: Optional[AISettings] = None):
        settings = settings or AISettings.from_env()
        self.settings = settings
        self.base_url = (base_url if base_url is not None else settings.external_url).strip()
        self.model = model if model is not None else settings.external_model
        self.timeout = timeout if timeout is not None else settings.external_timeout
        self._opener = opener or urllib.request.urlopen

    @property
    def configured(self) -> bool:
        return bool(self.settings.external_enabled
                    and self.settings.external_allow_customer_data
                    and self.base_url and self.model)

    def _check_gates(self) -> None:
        if not self.settings.external_enabled:
            raise ProviderDisabled(
                "External AI provider is disabled (EXTERNAL_AI_ENABLED is not true); "
                "no data was sent")
        if not self.settings.external_allow_customer_data:
            raise ProviderDisabled(
                "Sending customer data to an external provider is not allowed "
                "(EXTERNAL_AI_ALLOW_CUSTOMER_DATA is not true); no data was sent")
        if not self.base_url or not self.model:
            raise ProviderNotConfigured(
                "EXTERNAL_AI_URL and EXTERNAL_AI_MODEL must be set; no data was sent")

    def analyze(self, message: str, *, name: str = "", phone: str = "",
                company: str = "", service: str = "") -> dict[str, Any]:
        self._check_gates()  # before any network call or data use
        language = detect_language(f"{service} {message}")
        prompt = _build_prompt(message, name=name, phone=phone, company=company,
                               service=service, language=language)
        payload = json.dumps({"model": self.model, "input": prompt,
                              "response_format": "json"}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.settings.external_api_key:
            headers["Authorization"] = f"Bearer {self.settings.external_api_key}"
        request = urllib.request.Request(self.base_url, data=payload,
                                         headers=headers, method="POST")
        data = _call_json(self._opener, request, self.timeout, self.name)
        return _result_from_parsed(self._extract_parsed(data), source="external",
                                   model=self.model, message=message, name=name,
                                   phone=phone, company=company, service=service,
                                   language=language)

    @staticmethod
    def _extract_parsed(data: Any) -> dict[str, Any]:
        """Accept common external response shapes; reject anything else."""
        if isinstance(data, dict):
            if "category" in data or "suggested_response" in data:
                return _parse_model_json(data)
            for key in ("response", "output", "result"):
                if key in data:
                    return _parse_model_json(data[key])
            choices = data.get("choices")
            if isinstance(choices, list) and choices:
                message = choices[0].get("message") if isinstance(choices[0], dict) else None
                if isinstance(message, dict) and "content" in message:
                    return _parse_model_json(message["content"])
        raise ProviderResponseError("External provider returned an unrecognized response shape")


def get_provider(settings: Optional[AISettings] = None, *,
                 opener: Optional[Callable[..., Any]] = None) -> AIProvider:
    """Return the provider selected by ``AI_PROVIDER`` / *settings*.

    ``auto`` (default) picks Ollama when ``OLLAMA_URL`` is configured and
    the labelled keyword fallback otherwise; it never picks the external
    provider implicitly.  Explicit ``ollama``/``external`` selections are
    returned even when unconfigured/disabled so :func:`analyze_lead` can
    fall back with a clear, labelled reason.
    """
    settings = settings or AISettings.from_env()
    if settings.provider == "fallback":
        return KeywordFallbackProvider()
    if settings.provider == "ollama":
        return OllamaProvider(settings=settings, opener=opener)
    if settings.provider == "external":
        return ExternalAIProvider(settings=settings, opener=opener)
    # auto
    ollama = OllamaProvider(settings=settings, opener=opener)
    return ollama if ollama.configured else KeywordFallbackProvider()


def analyze_lead(message: str, *, name: str = "", phone: str = "", company: str = "",
                 service: str = "", provider: Optional[Any] = None,
                 settings: Optional[AISettings] = None) -> dict[str, Any]:
    """Analyze a lead with the selected provider, falling back to keywords.

    The fallback is always labelled (``source='fallback_keyword'``,
    ``is_ai=False``, ``fallback_reason`` set) -- it is never presented
    as AI output.  Drafts only: nothing is sent to customers here.
    """
    fallback = KeywordFallbackProvider()
    try:
        provider = provider if provider is not None else get_provider(settings)
    except Exception as exc:  # bad env config -> labelled fallback, never crash intake
        reason = str(exc) if isinstance(exc, ProviderError) else type(exc).__name__
        return fallback.analyze(message, name=name, phone=phone, company=company,
                                service=service,
                                fallback_reason=f"AI configuration error ({reason}); keyword fallback used.")
    if isinstance(provider, KeywordFallbackProvider):
        resolved = settings
        if resolved is None:
            try:
                resolved = AISettings.from_env()
            except Exception:
                resolved = AISettings()
        if resolved.provider == "fallback":
            reason = "Keyword fallback selected via AI_PROVIDER=fallback."
        elif resolved.is_production and resolved.ollama_url and _is_localhost_url(resolved.ollama_url) \
                and not resolved.allow_localhost_in_production:
            reason = ("OLLAMA_URL points to localhost in production; keyword fallback used. "
                      "Use a reachable model server or set AI_ALLOW_LOCALHOST_IN_PRODUCTION=true.")
        else:
            reason = "No AI model configured (set OLLAMA_URL to enable a local Ollama model)."
        return fallback.analyze(message, name=name, phone=phone, company=company,
                                service=service, fallback_reason=reason)
    try:
        return provider.analyze(message, name=name, phone=phone, company=company, service=service)
    except ProviderError as exc:  # disabled / unconfigured / timeout / bad output
        return fallback.analyze(
            message, name=name, phone=phone, company=company, service=service,
            fallback_reason=f"{exc}; keyword fallback used.")
    except Exception as exc:  # model down / unexpected -> labelled fallback
        return fallback.analyze(
            message, name=name, phone=phone, company=company, service=service,
            fallback_reason=f"AI model unavailable ({type(exc).__name__}); keyword fallback used.")
