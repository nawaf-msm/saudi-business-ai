"""Smart Lead analysis service for Saudi Business AI (Phase 3).

Provider abstraction
--------------------
* ``OllamaProvider`` -- talks to a *real* local language model served by
  Ollama.  It is used only when ``OLLAMA_URL`` is set in the environment
  (model name from ``OLLAMA_MODEL``, default ``llama3.1``).  Running Ollama
  locally costs nothing beyond the user's own hardware; no paid API is
  assumed or called.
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
import urllib.request
from typing import Any, Callable, Optional, Protocol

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

class LeadAIProvider(Protocol):
    def analyze(self, message: str, *, name: str = "", phone: str = "",
                company: str = "", service: str = "") -> dict[str, Any]:
        ...


class KeywordFallbackProvider:
    """Previous keyword classification, clearly labelled as fallback."""

    name = "fallback_keyword"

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

    def __init__(self, base_url: Optional[str] = None, model: Optional[str] = None,
                 timeout: Optional[float] = None,
                 opener: Optional[Callable[..., Any]] = None):
        self.base_url = (base_url or os.getenv("OLLAMA_URL", "")).rstrip("/")
        self.model = model or os.getenv("OLLAMA_MODEL", "llama3.1")
        self.timeout = timeout if timeout is not None else float(os.getenv("OLLAMA_TIMEOUT", "20"))
        self._opener = opener or urllib.request.urlopen

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    def _endpoint(self) -> str:
        if self.base_url.endswith("/api/generate"):
            return self.base_url
        return f"{self.base_url}/api/generate"

    def analyze(self, message: str, *, name: str = "", phone: str = "",
                company: str = "", service: str = "") -> dict[str, Any]:
        if not self.configured:
            raise RuntimeError("OLLAMA_URL is not configured")
        language = detect_language(f"{service} {message}")
        prompt = (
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
            "The suggested_response is a professional draft reply only; it will be approved by a human.\n\n"
            f"Known fields: name={name!r}, phone={phone!r}, company={company!r}, service={service!r}\n"
            f"Customer message: {message!r}"
        )
        payload = json.dumps({"model": self.model, "prompt": prompt, "stream": False,
                              "format": "json"}).encode("utf-8")
        request = urllib.request.Request(self._endpoint(), data=payload,
                                         headers={"Content-Type": "application/json"}, method="POST")
        with self._opener(request, timeout=self.timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
        raw = data.get("response", "")
        parsed = json.loads(raw[raw.index("{"):raw.rindex("}") + 1]) if isinstance(raw, str) else raw
        if not isinstance(parsed, dict):
            raise ValueError("Model did not return a JSON object")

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
            language=language, source="ollama", is_ai=True, model=self.model,
            extracted=extracted, category=category,
            cat_expl=str(parsed.get("classification_explanation") or ""),
            urgency=urgency, urgency_reason=str(parsed.get("urgency_reason") or ""),
            suggested_response=suggested.strip(),
        )


def get_provider() -> Optional[OllamaProvider]:
    """Return the configured model provider, or None if none is configured."""
    provider = OllamaProvider()
    return provider if provider.configured else None


def analyze_lead(message: str, *, name: str = "", phone: str = "", company: str = "",
                 service: str = "", provider: Optional[Any] = None) -> dict[str, Any]:
    """Analyze a lead with the configured model, falling back to keywords.

    The fallback is always labelled (``source='fallback_keyword'``,
    ``is_ai=False``, ``fallback_reason`` set) -- it is never presented
    as AI output.
    """
    provider = provider if provider is not None else get_provider()
    if provider is None:
        return KeywordFallbackProvider().analyze(
            message, name=name, phone=phone, company=company, service=service,
            fallback_reason="No AI model configured (set OLLAMA_URL to enable a local Ollama model).")
    try:
        return provider.analyze(message, name=name, phone=phone, company=company, service=service)
    except Exception as exc:  # model down / timeout / bad output -> labelled fallback
        return KeywordFallbackProvider().analyze(
            message, name=name, phone=phone, company=company, service=service,
            fallback_reason=f"AI model unavailable ({type(exc).__name__}); keyword fallback used.")
