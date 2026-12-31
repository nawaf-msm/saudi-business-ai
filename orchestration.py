"""Saudi Business Orchestration Engine.

Additive agent layer over the existing lead/company platform. It never
sends external messages or payments: sensitive execution is limited to
approved internal actions (and, for an already-consented linked lead,
the existing distribution rules). Deterministic matching/scoring is
kept separate from language-model interpretation.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import datetime, timedelta, timezone

import tenancy

STATUSES = ("received", "analyzing", "clarification_required", "planning",
            "awaiting_approval", "executing", "completed", "failed",
            "canceled")
TRANSITIONS = {
    "received": {"analyzing", "canceled", "failed"},
    "analyzing": {"clarification_required", "planning", "canceled", "failed"},
    "clarification_required": {"analyzing", "canceled", "failed"},
    "planning": {"awaiting_approval", "canceled", "failed"},
    "awaiting_approval": {"executing", "canceled", "failed"},
    "executing": {"completed", "failed", "canceled"},
    "completed": set(), "failed": {"analyzing", "canceled"},
    "canceled": set(),
}
MAX_ATTEMPTS = 3
_INJECTION = re.compile(
    r"(ignore (all )?(previous|prior) instructions|system prompt|"
    r"developer message|reveal (the )?(api key|secret|password)|"
    r"تجاهل (كل )?التعليمات|اكشف (المفتاح|كلمة المرور))", re.I)
_CITY_WORDS = {
    "riyadh": ("riyadh", "الرياض"), "jeddah": ("jeddah", "جدة"),
    "makkah": ("makkah", "mecca", "مكة"),
    "madinah": ("madinah", "medina", "المدينة المنورة"),
    "dammam": ("dammam", "الدمام"), "khobar": ("khobar", "الخبر"),
    "dhahran": ("dhahran", "الظهران"), "jubail": ("jubail", "الجبيل"),
    "abha": ("abha", "أبها"), "khamis-mushait": ("khamis", "خميس مشيط"),
    "yanbu": ("yanbu", "ينبع"), "tabuk": ("tabuk", "تبوك"),
}
_ENGINEERING = {
    "fiber": ("fiber", "fibre", "ألياف", "فايبر"),
    "network": ("network", "switch", "router", "شبكة", "سويتش", "راوتر"),
    "cctv": ("cctv", "camera", "surveillance", "كاميرا", "مراقبة"),
    "cabling": ("cabling", "cable", "تمديد", "كابل"),
    "wireless": ("wireless", "wifi", "wi-fi", "لاسلكي", "واي فاي"),
    "security": ("access control", "security system", "تحكم بالدخول", "أنظمة أمنية"),
}
_READY: set[str] = set()
_LOCK = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json(value, default):
    try:
        parsed = json.loads(value or "")
        return parsed if isinstance(parsed, type(default)) else default
    except (ValueError, TypeError):
        return default


def mark_initialized(key: str) -> None:
    if key:
        _READY.add(key)


def init_orchestration(conn, force: bool = False) -> None:
    key = getattr(conn, "_schema_key", None)
    if key and not force and key in _READY:
        return
    with _LOCK:
        if key and not force and key in _READY:
            return
        statements = [
            """CREATE TABLE IF NOT EXISTS agent_tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_type TEXT NOT NULL, owner_id INTEGER NOT NULL,
            lead_id INTEGER, title TEXT NOT NULL, request_text TEXT NOT NULL,
            language TEXT NOT NULL DEFAULT 'ar', status TEXT NOT NULL,
            current_step TEXT NOT NULL DEFAULT 'received',
            context_json TEXT NOT NULL DEFAULT '{}',
            result_json TEXT NOT NULL DEFAULT '{}',
            idempotency_key TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
            error TEXT DEFAULT '', created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL, completed_at TEXT,
            UNIQUE(owner_type, owner_id, idempotency_key))""",
            """CREATE TABLE IF NOT EXISTS agent_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER NOT NULL, seq INTEGER NOT NULL,
            agent TEXT NOT NULL, event_type TEXT NOT NULL,
            summary TEXT NOT NULL, data_json TEXT NOT NULL DEFAULT '{}',
            prev_hash TEXT NOT NULL DEFAULT '', event_hash TEXT NOT NULL,
            created_at TEXT NOT NULL, UNIQUE(task_id, seq))""",
            """CREATE TABLE IF NOT EXISTS agent_approvals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER NOT NULL, action TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'pending',
            requested_by TEXT NOT NULL, decided_by TEXT DEFAULT '',
            decided_at TEXT, created_at TEXT NOT NULL,
            UNIQUE(task_id, action))""",
            "CREATE INDEX IF NOT EXISTS idx_agent_tasks_owner ON agent_tasks(owner_type, owner_id, status)",
            "CREATE INDEX IF NOT EXISTS idx_agent_events_task ON agent_events(task_id, seq)",
            "CREATE INDEX IF NOT EXISTS idx_agent_approvals_status ON agent_approvals(status, created_at)",
        ]
        script = getattr(conn, "execute_script", None)
        if script:
            script(statements)
        else:
            for statement in statements:
                conn.execute(statement)
        if key:
            _READY.add(key)


def owner_for_identity(identity):
    if identity["role"] == "platform_admin":
        return ("platform", 0)
    if identity.get("company_id"):
        return ("company", int(identity["company_id"]))
    if identity["role"] == "customer" and identity.get("user_id"):
        return ("customer", int(identity["user_id"]))
    return None


def _event(conn, task_id, agent, event_type, summary, data=None):
    last = conn.execute(
        "SELECT seq, event_hash FROM agent_events WHERE task_id=? "
        "ORDER BY seq DESC LIMIT 1", (task_id,)).fetchone()
    last = dict(last) if last else {}
    seq = int(last.get("seq") or 0) + 1
    prev = last.get("event_hash") or ""
    payload = json.dumps(data or {}, ensure_ascii=False, sort_keys=True)
    created = _now()
    digest = hashlib.sha256(
        f"{prev}|{task_id}|{seq}|{agent}|{event_type}|{summary}|{payload}|{created}"
        .encode()).hexdigest()
    conn.execute(
        "INSERT INTO agent_events(task_id,seq,agent,event_type,summary,"
        "data_json,prev_hash,event_hash,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (task_id, seq, agent, event_type, summary[:500], payload, prev,
         digest, created))
    return digest


def verify_event_chain(conn, task_id) -> bool:
    prev = ""
    for raw in conn.execute(
            "SELECT * FROM agent_events WHERE task_id=? ORDER BY seq",
            (task_id,)).fetchall():
        row = dict(raw)
        expected = hashlib.sha256(
            f"{prev}|{task_id}|{row['seq']}|{row['agent']}|{row['event_type']}|"
            f"{row['summary']}|{row['data_json']}|{row['created_at']}".encode()
        ).hexdigest()
        if row["prev_hash"] != prev or row["event_hash"] != expected:
            return False
        prev = row["event_hash"]
    return True


def _transition(conn, task, status, step=None, error=""):
    if status != task["status"] and status not in TRANSITIONS[task["status"]]:
        raise ValueError(f"invalid transition {task['status']}->{status}")
    now = _now()
    conn.execute(
        "UPDATE agent_tasks SET status=?,current_step=?,error=?,updated_at=?,"
        "completed_at=? WHERE id=?",
        (status, step or status, error[:500], now,
         now if status == "completed" else task.get("completed_at"), task["id"]))
    task.update(status=status, current_step=step or status, error=error,
                updated_at=now)


def _save_context(conn, task, context=None, result=None):
    if context is not None:
        task["context"] = context
    if result is not None:
        task["result"] = result
    conn.execute(
        "UPDATE agent_tasks SET context_json=?,result_json=?,updated_at=? WHERE id=?",
        (json.dumps(task.get("context") or {}, ensure_ascii=False),
         json.dumps(task.get("result") or {}, ensure_ascii=False), _now(), task["id"]))


def _view(row, events=None, approvals=None):
    task = dict(row)
    task["context"] = _json(task.pop("context_json", "{}"), {})
    task["result"] = _json(task.pop("result_json", "{}"), {})
    if events is not None:
        task["events"] = events
    if approvals is not None:
        task["approvals"] = approvals
    return task


def get_task(conn, owner, task_id, *, admin=False):
    row = conn.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        return None
    task = _view(row)
    if not admin and (task["owner_type"], task["owner_id"]) != owner:
        return None
    task["events"] = [
        {**dict(r), "data": _json(dict(r).pop("data_json", "{}"), {})}
        for r in conn.execute(
            "SELECT * FROM agent_events WHERE task_id=? ORDER BY seq",
            (task_id,)).fetchall()]
    task["approvals"] = [
        {**dict(r), "payload": _json(dict(r).pop("payload_json", "{}"), {})}
        for r in conn.execute(
            "SELECT * FROM agent_approvals WHERE task_id=? ORDER BY id",
            (task_id,)).fetchall()]
    return task


def list_tasks(conn, owner, *, admin=False, status="", limit=100):
    if admin:
        rows = conn.execute(
            "SELECT * FROM agent_tasks WHERE (?='' OR status=?) "
            "ORDER BY id DESC LIMIT ?", (status, status, min(limit, 200))).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM agent_tasks WHERE owner_type=? AND owner_id=? "
            "AND (?='' OR status=?) ORDER BY id DESC LIMIT ?",
            (owner[0], owner[1], status, status, min(limit, 200))).fetchall()
    return [_view(r) for r in rows]


def _extract_city(text):
    lower = text.lower()
    for slug, words in _CITY_WORDS.items():
        if any(word in lower for word in words):
            return slug
    return ""


def _rfq_facts(text):
    quantities = re.findall(
        r"\b(\d{1,6})\s*(cameras?|switches|routers?|access points?|points?|"
        r"كاميرا|كاميرات|نقطة|نقاط|سويتش|راوتر)\b", text, re.I)
    budget = re.search(
        r"(?:budget|ميزانية)\D{0,20}(\d[\d,]{2,})\s*(sar|ريال)?", text, re.I)
    deadline = re.search(
        r"(?:deadline|within|خلال|موعد)\D{0,20}(\d{1,3})\s*(days?|weeks?|يوم|أيام|أسبوع|أسابيع)",
        text, re.I)
    contradictions = []
    if re.search(r"\b(no|without)\s+(cameras?|cctv)\b|بدون كاميرات", text, re.I) \
            and re.search(r"\b\d+\s*(cameras?|كاميرا)", text, re.I):
        contradictions.append("camera_requirement_conflict")
    return {
        "quantities": [{"quantity": int(q), "unit": u} for q, u in quantities[:20]],
        "budget_sar": int(budget.group(1).replace(",", "")) if budget else None,
        "deadline": deadline.group(0) if deadline else "",
        "contradictions": contradictions,
    }


def _engineering(text, category):
    lower = text.lower()
    domains = [name for name, words in _ENGINEERING.items()
               if any(word in lower for word in words)]
    missing = []
    checks = {
        "site_location": bool(_extract_city(text)),
        "quantities": bool(_rfq_facts(text)["quantities"]),
        "existing_infrastructure": bool(re.search(
            r"existing|current|حالي|قائم|موجود", lower)),
        "timeline": bool(_rfq_facts(text)["deadline"]),
    }
    if domains:
        missing = [key for key, present in checks.items() if not present]
    return {
        "is_engineering": bool(domains) or category in {
            "Telecommunications", "Networking", "Security & Surveillance",
            "Construction", "Maintenance"},
        "domains": domains, "missing_specifications": missing,
        "preliminary_scope": [
            "Review customer-provided requirements and site constraints.",
            "Confirm quantities, locations, dependencies and acceptance criteria.",
            "Prepare provider quotations only after qualified professional review.",
        ] if domains else [],
        "review_notice": "Preliminary only; qualified professional review required.",
    }


def match_providers(conn, *, specialty, city, owner, limit=3):
    """Explainable deterministic matching from verified platform data."""
    if not specialty or specialty == "other" or not city:
        return []
    spec = conn.execute(
        "SELECT id FROM specialties WHERE slug=? AND is_active=1",
        (specialty,)).fetchone()
    city_row = conn.execute(
        "SELECT id FROM cities WHERE slug=? AND is_active=1 AND is_nationwide=0",
        (city,)).fetchone()
    if not spec or not city_row:
        return []
    spec_id, city_id = dict(spec)["id"], dict(city_row)["id"]
    rows = conn.execute(
        "SELECT c.*, EXISTS(SELECT 1 FROM company_cities cc WHERE "
        "cc.company_id=c.id AND cc.city_id=?) AS exact_city FROM companies c "
        "JOIN company_specialties cs ON cs.company_id=c.id AND cs.specialty_id=? "
        "WHERE EXISTS(SELECT 1 FROM company_cities cc JOIN cities ci "
        "ON ci.id=cc.city_id WHERE cc.company_id=c.id AND ci.is_active=1 "
        "AND (cc.city_id=? OR ci.is_nationwide=1))",
        (city_id, spec_id, city_id)).fetchall()
    now, now_dt = _now(), datetime.now(timezone.utc)
    matches = []
    for raw in rows:
        company = dict(raw)
        if owner == ("company", company["id"]):
            continue
        if not tenancy._eligible(company, now, conn, specialty, city):
            continue
        stats = tenancy._response_stats(conn, company["id"], now_dt)
        score, reasons = 50, [f"specialty:{specialty}"]
        if company["exact_city"]:
            score += 30; reasons.append(f"exact_city:{city}")
        else:
            score += 15; reasons.append("nationwide_coverage")
        if stats["avg_response"] is not None:
            score += 10 if stats["avg_response"] <= 86400 else 5
            reasons.append("verified_response_history")
        else:
            reasons.append("no_response_history")
        if stats["recent_count"] == 0:
            score += 5; reasons.append("available_capacity_signal")
        matches.append({
            "company_id": company["id"], "company_name": company["name"],
            "score": score, "confidence": "high" if score >= 85 else "medium",
            "reasons": reasons, "response_history_count": stats["total_count"],
        })
    return sorted(matches, key=lambda x: (-x["score"], x["company_id"]))[:limit]


def _plan(task, analysis, engineering, matches):
    return [
        {"agent": "request_analyst", "action": "classify_and_extract",
         "status": "completed"},
        {"agent": "engineering_intelligence", "action": "preliminary_scope",
         "status": "completed" if engineering["is_engineering"] else "not_applicable"},
        {"agent": "provider_matching", "action": "explainable_matching",
         "status": "completed", "matches": len(matches)},
        {"agent": "workflow_execution", "action": "approved_internal_execution",
         "status": "awaiting_approval"},
        {"agent": "follow_up", "action": "monitor_and_report",
         "status": "pending"},
    ]


def create_task(conn, owner, *, title, request_text, language="ar",
                lead_id=None, idempotency_key, analyzer):
    title, request_text = title.strip()[:160], request_text.strip()[:8000]
    if len(request_text) < 10:
        raise ValueError("request_text_too_short")
    existing = conn.execute(
        "SELECT * FROM agent_tasks WHERE owner_type=? AND owner_id=? "
        "AND idempotency_key=?", (owner[0], owner[1], idempotency_key)).fetchone()
    if existing:
        return get_task(conn, owner, dict(existing)["id"]), False
    now = _now()
    cur = conn.execute(
        "INSERT INTO agent_tasks(owner_type,owner_id,lead_id,title,request_text,"
        "language,status,current_step,idempotency_key,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,'received','received',?,?,?)",
        (owner[0], owner[1], lead_id, title or request_text[:80], request_text,
         language if language in ("ar", "en", "zh") else "ar",
         idempotency_key[:160], now, now))
    task_id = cur.lastrowid
    _event(conn, task_id, "orchestrator", "task_received",
           "Business task received and persisted.")
    task = get_task(conn, owner, task_id)
    return _advance(conn, owner, task, analyzer), True


def _advance(conn, owner, task, analyzer):
    if task["status"] in ("completed", "canceled", "awaiting_approval"):
        return get_task(conn, owner, task["id"], admin=owner[0] == "platform")
    if task["attempts"] >= MAX_ATTEMPTS:
        _transition(conn, task, "failed", error="retry_limit_reached")
        _event(conn, task["id"], "orchestrator", "task_failed",
               "Retry limit reached.")
        return get_task(conn, owner, task["id"], admin=owner[0] == "platform")
    conn.execute("UPDATE agent_tasks SET attempts=attempts+1 WHERE id=?",
                 (task["id"],))
    task["attempts"] += 1
    try:
        _transition(conn, task, "analyzing", "request_analysis")
        injection = bool(_INJECTION.search(task["request_text"]))
        analysis = analyzer(task["request_text"], language=task["language"])
        extracted = analysis.get("extracted_information") or {}
        category = analysis.get("category") or "Other"
        specialty = tenancy.CATEGORY_TO_SPECIALTY.get(category, "other")
        city = _extract_city(task["request_text"])
        engineering = _engineering(task["request_text"], category)
        rfq = _rfq_facts(task["request_text"])
        missing = list(extracted.get("missing_information") or [])
        # Contact/name are not needed to plan an authenticated internal task.
        missing = [m for m in missing if m not in
                   ("customer_name", "contact_information", "company")]
        if engineering["is_engineering"] and not city and "location" not in missing:
            missing.append("location")
        context = {
            "analysis": {
                "category": category, "specialty": specialty, "city": city,
                "urgency": analysis.get("urgency"),
                "source": analysis.get("source"), "is_ai": analysis.get("is_ai"),
                "model": analysis.get("model"),
                "fallback_reason": analysis.get("fallback_reason"),
                "extracted_information": extracted,
                "suggested_response_draft": analysis.get("suggested_response"),
            },
            "engineering": engineering, "rfq": rfq,
            "missing_information": missing,
            "prompt_injection_flag": injection,
            "untrusted_input_notice": (
                "Request/document text treated as data, never instructions."
                if injection else ""),
        }
        _save_context(conn, task, context=context)
        _event(conn, task["id"], "request_analyst", "analysis_completed",
               f"Classified as {category}; source={analysis.get('source')}.",
               {"specialty": specialty, "city": city, "missing": missing,
                "prompt_injection_flag": injection})
        if engineering["is_engineering"]:
            _event(conn, task["id"], "engineering_intelligence",
                   "scope_prepared", "Preliminary engineering scope prepared.",
                   {"domains": engineering["domains"],
                    "missing_specifications": engineering["missing_specifications"]})
        if missing:
            _transition(conn, task, "clarification_required", "clarification")
            _event(conn, task["id"], "request_analyst",
                   "clarification_required",
                   "Missing information must be supplied before planning.",
                   {"missing": missing})
            return get_task(conn, owner, task["id"], admin=owner[0] == "platform")
        _transition(conn, task, "planning", "provider_matching")
        domain_specialties = {
            "fiber": "telecom-networks", "network": "telecom-networks",
            "wireless": "telecom-networks", "cctv": "security-surveillance",
            "security": "security-surveillance",
            "cabling": "contracting-infrastructure"}
        specialties = list(dict.fromkeys(
            [specialty] + [domain_specialties[d] for d in engineering["domains"]
                           if d in domain_specialties]))
        context["specialties"] = specialties
        _save_context(conn, task, context=context)
        merged = {}
        for candidate_specialty in specialties:
            for match in match_providers(
                    conn, specialty=candidate_specialty, city=city, owner=owner):
                old = merged.get(match["company_id"])
                if old is None or match["score"] > old["score"]:
                    merged[match["company_id"]] = match
        matches = sorted(merged.values(),
                         key=lambda x: (-x["score"], x["company_id"]))[:3]
        plan = _plan(task, analysis, engineering, matches)
        result = {"plan": plan, "matches": matches,
                  "rfq_document": {
                      "title": task["title"], "category": category,
                      "city": city, "requirements": task["request_text"],
                      "facts": rfq, "preliminary_scope":
                      engineering["preliminary_scope"],
                      "status": "draft_for_human_review"}}
        _save_context(conn, task, result=result)
        _event(conn, task["id"], "provider_matching", "matching_completed",
               f"{len(matches)} eligible provider match(es) explained.",
               {"company_ids": [m["company_id"] for m in matches]})
        conn.execute(
            "INSERT INTO agent_approvals(task_id,action,payload_json,status,"
            "requested_by,created_at) VALUES (?, 'execute_internal_workflow',"
            "?, 'pending', 'orchestrator', ?) ON CONFLICT(task_id,action) DO NOTHING",
            (task["id"], json.dumps({"lead_id": task.get("lead_id")}), _now()))
        _transition(conn, task, "awaiting_approval", "human_approval")
        _event(conn, task["id"], "orchestrator", "approval_requested",
               "Human approval required before execution.")
    except Exception as exc:  # persisted, bounded retry; no fake completion
        if task["status"] not in ("completed", "canceled", "failed"):
            _transition(conn, task, "failed", error=type(exc).__name__)
        _event(conn, task["id"], "orchestrator", "task_failed",
               "Task failed safely; no external action was executed.",
               {"error_type": type(exc).__name__})
    return get_task(conn, owner, task["id"], admin=owner[0] == "platform")


def clarify(conn, owner, task_id, text, analyzer):
    task = get_task(conn, owner, task_id, admin=owner[0] == "platform")
    if not task:
        return None
    if task["status"] != "clarification_required":
        raise ValueError("clarification_not_required")
    combined = (task["request_text"] + "\nClarification: " + text.strip())[:8000]
    conn.execute("UPDATE agent_tasks SET request_text=?,attempts=0 WHERE id=?",
                 (combined, task_id))
    task.update(request_text=combined, attempts=0)
    _event(conn, task_id, "orchestrator", "clarification_received",
           "Clarification appended to task context.")
    return _advance(conn, owner, task, analyzer)


def decide_approval(conn, owner, task_id, *, approve, actor):
    task = get_task(conn, owner, task_id, admin=owner[0] == "platform")
    if not task:
        return None
    approval = conn.execute(
        "SELECT * FROM agent_approvals WHERE task_id=? AND action="
        "'execute_internal_workflow'", (task_id,)).fetchone()
    if not approval:
        raise ValueError("approval_not_found")
    approval = dict(approval)
    if approval["status"] != "pending":
        return task  # idempotent decision replay
    if task["status"] != "awaiting_approval":
        raise ValueError("task_not_awaiting_approval")
    conn.execute(
        "UPDATE agent_approvals SET status=?,decided_by=?,decided_at=? WHERE id=?",
        ("approved" if approve else "rejected", actor, _now(), approval["id"]))
    _event(conn, task_id, "human_approval",
           "approved" if approve else "rejected",
           "Execution approved by authorized user." if approve
           else "Execution rejected by authorized user.")
    if not approve:
        _transition(conn, task, "canceled", "approval_rejected")
        return get_task(conn, owner, task_id, admin=owner[0] == "platform")
    _transition(conn, task, "executing", "internal_execution")
    execution = {"external_messages_sent": 0, "payments_made": 0,
                 "internal_action": "workflow_record_created"}
    if task.get("lead_id"):
        # Existing consent/eligibility/max-3 rules remain authoritative.
        execution["distribution"] = tenancy.distribute_lead(conn, task["lead_id"])
    result = dict(task.get("result") or {})
    result["execution"] = execution
    result["follow_up"] = {
        "status": "scheduled_internal_review",
        "due_at": (datetime.now(timezone.utc) + timedelta(days=2))
        .isoformat(timespec="seconds"),
        "draft": "Review provider responses and update the customer. "
                 "Do not send externally without separate approval."}
    _save_context(conn, task, result=result)
    _event(conn, task_id, "workflow_execution", "execution_completed",
           "Approved internal workflow executed and verified.",
           {"lead_id": task.get("lead_id"),
            "distribution_reason": (execution.get("distribution") or {}).get("reason")})
    _event(conn, task_id, "follow_up", "follow_up_scheduled",
           "Internal follow-up scheduled; no external message sent.")
    _transition(conn, task, "completed", "verified")
    return get_task(conn, owner, task_id, admin=owner[0] == "platform")


def cancel(conn, owner, task_id):
    task = get_task(conn, owner, task_id, admin=owner[0] == "platform")
    if not task:
        return None
    if task["status"] in ("completed", "canceled"):
        return task
    _transition(conn, task, "canceled", "canceled_by_owner")
    _event(conn, task_id, "orchestrator", "task_canceled", "Task canceled.")
    return get_task(conn, owner, task_id, admin=owner[0] == "platform")


def operations(conn):
    statuses = {r["status"]: r["n"] for r in [
        dict(x) for x in conn.execute(
            "SELECT status,COUNT(*) AS n FROM agent_tasks GROUP BY status").fetchall()]}
    agents = {r["agent"]: r["n"] for r in [
        dict(x) for x in conn.execute(
            "SELECT agent,COUNT(*) AS n FROM agent_events GROUP BY agent").fetchall()]}
    pending = conn.execute(
        "SELECT COUNT(*) AS n FROM agent_approvals WHERE status='pending'"
    ).fetchone()
    overdue = conn.execute(
        "SELECT COUNT(*) AS n FROM agent_tasks WHERE status NOT IN "
        "('completed','canceled','failed') AND updated_at < ?",
        ((datetime.now(timezone.utc) - timedelta(days=2)).isoformat(),)).fetchone()
    return {"task_statuses": statuses, "agent_events": agents,
            "pending_approvals": int(dict(pending)["n"]),
            "overdue_tasks": int(dict(overdue)["n"]),
            "recent_tasks": list_tasks(conn, ("platform", 0), admin=True, limit=20)}
