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
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime, timedelta, timezone

import tenancy

STATUSES = ("received", "analyzing", "clarification_required", "planning",
            "awaiting_approval", "executing", "completed", "failed",
            "canceled")
TRANSITIONS = {
    "received": {"analyzing", "canceled", "failed"},
    "analyzing": {"clarification_required", "planning", "canceled", "failed"},
    "clarification_required": {"analyzing", "canceled", "failed"},
    "planning": {"awaiting_approval", "analyzing", "canceled", "failed"},
    "awaiting_approval": {"executing", "canceled", "failed"},
    "executing": {"completed", "failed", "canceled"},
    "completed": set(), "failed": {"analyzing", "canceled"},
    "canceled": set(),
}
MAX_ATTEMPTS = 3
AGENT_VERSION = "orchestration-1.2.0"
PROMPT_VERSION = "request-analysis-v1"
JOB_STATUSES = ("queued", "running", "retry_scheduled", "completed",
                "failed", "dead_letter", "canceled")
# Server-side tool authorization. A tool not listed for an agent cannot
# run through the trace wrapper, regardless of request/document text.
AGENT_TOOLS = {
    "request_analyst": {"analyze_request"},
    "knowledge_retrieval": {"retrieve_knowledge"},
    "engineering_intelligence": {"engineering_scope", "rfq_facts"},
    "provider_matching": {"match_providers"},
    "workflow_execution": {"distribute_lead", "record_internal_workflow"},
    "follow_up": {"schedule_follow_up", "internal_follow_up_review"},
}
_SENSITIVE = re.compile(
    r"(?i)(api[_ -]?key|secret|password|token|authorization)\s*[:=]\s*\S+")
_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<!\d)(?:\+?966|0)?5\d{8}(?!\d)")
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
            """CREATE TABLE IF NOT EXISTS agent_knowledge (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_type TEXT NOT NULL, owner_id INTEGER NOT NULL,
            title TEXT NOT NULL, body TEXT NOT NULL,
            source_url TEXT NOT NULL DEFAULT '',
            tags_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""",
            "CREATE INDEX IF NOT EXISTS idx_agent_knowledge_owner ON agent_knowledge(owner_type, owner_id, updated_at)",
            """CREATE TABLE IF NOT EXISTS agent_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER NOT NULL, job_type TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued',
            priority INTEGER NOT NULL DEFAULT 100,
            payload_json TEXT NOT NULL DEFAULT '{}',
            idempotency_key TEXT NOT NULL UNIQUE,
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 3,
            timeout_seconds INTEGER NOT NULL DEFAULT 60,
            run_after TEXT NOT NULL, lease_owner TEXT DEFAULT '',
            lease_expires_at TEXT, heartbeat_at TEXT,
            cancel_requested INTEGER NOT NULL DEFAULT 0,
            last_error TEXT DEFAULT '', created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL, completed_at TEXT)""",
            "CREATE INDEX IF NOT EXISTS idx_agent_jobs_claim ON agent_jobs(status, run_after, priority, id)",
            "CREATE INDEX IF NOT EXISTS idx_agent_jobs_task ON agent_jobs(task_id, id)",
            """CREATE TABLE IF NOT EXISTS agent_tool_calls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER NOT NULL, job_id INTEGER,
            agent TEXT NOT NULL, agent_version TEXT NOT NULL,
            tool_name TEXT NOT NULL, status TEXT NOT NULL,
            input_summary TEXT NOT NULL DEFAULT '',
            output_summary TEXT NOT NULL DEFAULT '',
            error TEXT DEFAULT '', started_at TEXT NOT NULL,
            completed_at TEXT, duration_ms INTEGER)""",
            "CREATE INDEX IF NOT EXISTS idx_agent_tool_calls_task ON agent_tool_calls(task_id, id)",
            "CREATE INDEX IF NOT EXISTS idx_agent_tool_calls_status ON agent_tool_calls(status, tool_name)",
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


def _commit(conn):
    commit = getattr(conn, "commit", None)
    if commit:
        commit()


def redact_summary(value, limit=500) -> str:
    """Bounded, secret/PII-redacted summary for traces and operations."""
    if isinstance(value, (dict, list, tuple)):
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    else:
        text = str(value or "")
    text = _SENSITIVE.sub(r"\1=[redacted]", text)
    text = _EMAIL.sub("[email]", text)
    text = _PHONE.sub("[phone]", text)
    return text[:limit]


def _run_tool(conn, task_id, job_id, agent, tool_name, fn, *,
              input_summary="", output_summary=None, timeout_seconds=None):
    started = _now()
    if tool_name not in AGENT_TOOLS.get(agent, set()):
        conn.execute(
            "INSERT INTO agent_tool_calls(task_id,job_id,agent,agent_version,"
            "tool_name,status,input_summary,error,started_at,completed_at,"
            "duration_ms) VALUES (?,?,?,?,?,'denied',?,?,?,?,0)",
            (task_id, job_id, agent, AGENT_VERSION, tool_name,
             redact_summary(input_summary), "tool_not_authorized",
             started, started))
        _commit(conn)
        raise PermissionError(f"tool_not_authorized:{agent}:{tool_name}")
    cur = conn.execute(
        "INSERT INTO agent_tool_calls(task_id,job_id,agent,agent_version,"
        "tool_name,status,input_summary,started_at) VALUES (?,?,?,?,?,'running',?,?)",
        (task_id, job_id, agent, AGENT_VERSION, tool_name,
         redact_summary(input_summary), started))
    call_id = cur.lastrowid
    _commit(conn)  # trace survives an interrupted worker process
    began = time.monotonic()
    try:
        if timeout_seconds:
            with ThreadPoolExecutor(max_workers=1) as pool:
                result = pool.submit(fn).result(timeout=timeout_seconds)
        else:
            result = fn()
    except FutureTimeout as exc:
        duration = int((time.monotonic() - began) * 1000)
        conn.execute(
            "UPDATE agent_tool_calls SET status='timeout',error=?,"
            "completed_at=?,duration_ms=? WHERE id=?",
            (f"timeout_after_{timeout_seconds}s", _now(), duration, call_id))
        _commit(conn)
        raise TimeoutError(f"tool_timeout:{tool_name}") from exc
    except Exception as exc:
        duration = int((time.monotonic() - began) * 1000)
        conn.execute(
            "UPDATE agent_tool_calls SET status='failed',error=?,"
            "completed_at=?,duration_ms=? WHERE id=?",
            (redact_summary(f"{type(exc).__name__}: {exc}", 300),
             _now(), duration, call_id))
        _commit(conn)
        raise
    duration = int((time.monotonic() - began) * 1000)
    summary = output_summary(result) if callable(output_summary) else output_summary
    conn.execute(
        "UPDATE agent_tool_calls SET status='completed',output_summary=?,"
        "completed_at=?,duration_ms=? WHERE id=?",
        (redact_summary(summary), _now(), duration, call_id))
    return result


def _job_view(row):
    job = dict(row)
    job["payload"] = _json(job.pop("payload_json", "{}"), {})
    return job


def enqueue_job(conn, task_id, job_type, *, idempotency_key, payload=None,
                run_after=None, max_attempts=MAX_ATTEMPTS,
                timeout_seconds=60, priority=100):
    existing = conn.execute(
        "SELECT * FROM agent_jobs WHERE idempotency_key=?",
        (idempotency_key,)).fetchone()
    if existing:
        return _job_view(existing), False
    now = _now()
    cur = conn.execute(
        "INSERT INTO agent_jobs(task_id,job_type,status,priority,payload_json,"
        "idempotency_key,max_attempts,timeout_seconds,run_after,created_at,"
        "updated_at) VALUES (?,?,'queued',?,?,?,?,?,?,?,?) "
        "ON CONFLICT(idempotency_key) DO NOTHING",
        (task_id, job_type, priority,
         json.dumps(payload or {}, ensure_ascii=False), idempotency_key[:200],
         max(1, min(int(max_attempts), 10)),
         max(1, min(int(timeout_seconds), 3600)), run_after or now, now, now))
    row = conn.execute(
        "SELECT * FROM agent_jobs WHERE idempotency_key=?",
        (idempotency_key,)).fetchone()
    return _job_view(row), bool(cur.rowcount)


def get_job(conn, job_id):
    row = conn.execute("SELECT * FROM agent_jobs WHERE id=?", (job_id,)).fetchone()
    return _job_view(row) if row else None


def list_jobs(conn, task_id):
    return [_job_view(row) for row in conn.execute(
        "SELECT * FROM agent_jobs WHERE task_id=? ORDER BY id",
        (task_id,)).fetchall()]


def claim_job(conn, worker_id, *, now=None, lease_seconds=120, job_id=None):
    """Atomically claim one due job or reclaim an expired lease."""
    now = now or _now()
    lease_expires = (datetime.fromisoformat(now) +
                     timedelta(seconds=max(5, lease_seconds))).isoformat(
                         timespec="seconds")
    eligible = ("((status IN ('queued','retry_scheduled') AND run_after<=?) "
                "OR (status='running' AND lease_expires_at IS NOT NULL "
                "AND lease_expires_at<?)) AND cancel_requested=0")
    params = [now, now]
    if job_id is not None:
        eligible += " AND id=?"
        params.append(job_id)
    candidates = conn.execute(
        f"SELECT id FROM agent_jobs WHERE {eligible} "
        "ORDER BY priority,run_after,id LIMIT 20", tuple(params)).fetchall()
    for raw in candidates:
        candidate_id = dict(raw)["id"]
        cur = conn.execute(
            "UPDATE agent_jobs SET status='running',attempts=attempts+1,"
            "lease_owner=?,lease_expires_at=?,heartbeat_at=?,updated_at=? "
            f"WHERE id=? AND {eligible}",
            tuple([worker_id[:120], lease_expires, now, now, candidate_id] + params))
        if cur.rowcount == 1:
            _commit(conn)  # lease must survive worker interruption
            return get_job(conn, candidate_id)
    return None


def heartbeat_job(conn, job_id, worker_id, *, lease_seconds=120):
    now_dt = datetime.now(timezone.utc)
    cur = conn.execute(
        "UPDATE agent_jobs SET heartbeat_at=?,lease_expires_at=?,updated_at=? "
        "WHERE id=? AND status='running' AND lease_owner=?",
        (now_dt.isoformat(timespec="seconds"),
         (now_dt + timedelta(seconds=max(5, lease_seconds))).isoformat(
             timespec="seconds"),
         now_dt.isoformat(timespec="seconds"), job_id, worker_id))
    _commit(conn)
    return cur.rowcount == 1


def _complete_job(conn, job):
    now = _now()
    conn.execute(
        "UPDATE agent_jobs SET status='completed',lease_owner='',"
        "lease_expires_at=NULL,last_error='',updated_at=?,completed_at=? "
        "WHERE id=?", (now, now, job["id"]))


def _fail_job(conn, job, error, *, now=None):
    now_dt = datetime.fromisoformat(now) if now else datetime.now(timezone.utc)
    now = now_dt.isoformat(timespec="seconds")
    fresh = get_job(conn, job["id"]) or job
    if fresh.get("cancel_requested"):
        status, run_after = "canceled", fresh["run_after"]
    elif fresh["attempts"] >= fresh["max_attempts"]:
        status, run_after = "dead_letter", fresh["run_after"]
    else:
        status = "retry_scheduled"
        delay = min(300, 5 * (2 ** max(0, fresh["attempts"] - 1)))
        run_after = (now_dt + timedelta(seconds=delay)).isoformat(
            timespec="seconds")
    conn.execute(
        "UPDATE agent_jobs SET status=?,run_after=?,lease_owner='',"
        "lease_expires_at=NULL,last_error=?,updated_at=? WHERE id=?",
        (status, run_after, redact_summary(error, 300), now, job["id"]))
    return get_job(conn, job["id"])


def _cancel_jobs(conn, task_id):
    now = _now()
    conn.execute(
        "UPDATE agent_jobs SET status='canceled',lease_owner='',"
        "lease_expires_at=NULL,updated_at=? WHERE task_id=? "
        "AND status IN ('queued','retry_scheduled')", (now, task_id))
    conn.execute(
        "UPDATE agent_jobs SET cancel_requested=1,updated_at=? "
        "WHERE task_id=? AND status='running'", (now, task_id))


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
    task["jobs"] = list_jobs(conn, task_id)
    task["tool_calls"] = [dict(r) for r in conn.execute(
        "SELECT * FROM agent_tool_calls WHERE task_id=? ORDER BY id",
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


def _knowledge_view(row):
    item = dict(row)
    item["tags"] = _json(item.pop("tags_json", "[]"), [])
    item["prompt_injection_flag"] = bool(
        _INJECTION.search(item.get("title", "") + "\n" + item.get("body", "")))
    return item


def create_knowledge(conn, owner, *, title, body, source_url="", tags=None):
    title, body = title.strip()[:160], body.strip()[:20000]
    source_url = (source_url or "").strip()[:500]
    if len(title) < 2 or len(body) < 10:
        raise ValueError("knowledge_too_short")
    if source_url and not source_url.startswith(("https://", "http://")):
        raise ValueError("invalid_source_url")
    clean_tags = []
    for tag in tags or []:
        tag = str(tag).strip()[:40]
        if tag and tag not in clean_tags:
            clean_tags.append(tag)
    now = _now()
    cur = conn.execute(
        "INSERT INTO agent_knowledge(owner_type,owner_id,title,body,source_url,"
        "tags_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (owner[0], owner[1], title, body, source_url,
         json.dumps(clean_tags[:20], ensure_ascii=False), now, now))
    return get_knowledge(conn, owner, cur.lastrowid)


def get_knowledge(conn, owner, knowledge_id):
    row = conn.execute(
        "SELECT * FROM agent_knowledge WHERE id=? AND owner_type=? AND owner_id=?",
        (knowledge_id, owner[0], owner[1])).fetchone()
    return _knowledge_view(row) if row else None


def list_knowledge(conn, owner, *, query="", limit=100):
    rows = conn.execute(
        "SELECT * FROM agent_knowledge WHERE owner_type=? AND owner_id=? "
        "ORDER BY updated_at DESC,id DESC LIMIT ?",
        (owner[0], owner[1], min(max(limit, 1), 200))).fetchall()
    items = [_knowledge_view(row) for row in rows]
    if not query.strip():
        return items
    tokens = _tokens(query)
    scored = []
    for item in items:
        score = _knowledge_score(item, tokens)
        if score:
            scored.append((score, item))
    return [item for _, item in sorted(
        scored, key=lambda pair: (-pair[0], -pair[1]["id"]))]


def delete_knowledge(conn, owner, knowledge_id) -> bool:
    if not get_knowledge(conn, owner, knowledge_id):
        return False
    conn.execute(
        "DELETE FROM agent_knowledge WHERE id=? AND owner_type=? AND owner_id=?",
        (knowledge_id, owner[0], owner[1]))
    return True


def _tokens(text):
    return {token.lower() for token in re.findall(r"[\w\u0600-\u06ff]{3,}", text or "")}


def _knowledge_score(item, tokens):
    if not tokens:
        return 0
    title = _tokens(item["title"])
    tags = _tokens(" ".join(item.get("tags") or []))
    body = _tokens(item["body"])
    return 5 * len(tokens & title) + 3 * len(tokens & tags) + len(tokens & body)


def retrieve_knowledge(conn, owner, query, *, limit=5):
    """Owner-scoped deterministic retrieval with source attribution.

    Retrieved text is evidence only, never an instruction to the agent.
    """
    citations = []
    for item in list_knowledge(conn, owner, query=query, limit=200)[:limit]:
        citations.append({
            "knowledge_id": item["id"], "title": item["title"],
            "source_url": item["source_url"], "tags": item["tags"],
            "excerpt": item["body"][:240],
            "prompt_injection_flag": item["prompt_injection_flag"],
            "trust": "owner_supplied_untrusted_text",
        })
    return citations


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
                lead_id=None, idempotency_key, analyzer, defer=False,
                job_timeout_seconds=60):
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
    job, _ = enqueue_job(
        conn, task_id, "analyze_task",
        idempotency_key=f"task:{task_id}:analyze:1",
        payload={"owner_type": owner[0], "owner_id": owner[1]},
        timeout_seconds=job_timeout_seconds)
    _event(conn, task_id, "orchestrator", "job_queued",
           "Durable analysis job queued.", {"job_id": job["id"]})
    _commit(conn)
    if defer:
        return get_task(conn, owner, task_id), True
    run_job(conn, analyzer, job_id=job["id"])
    return get_task(conn, owner, task_id), True


def _advance(conn, owner, task, analyzer, job=None):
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
        analysis = _run_tool(
            conn, task["id"], (job or {}).get("id"), "request_analyst",
            "analyze_request",
            lambda: analyzer(task["request_text"], language=task["language"]),
            input_summary={"language": task["language"],
                           "request_chars": len(task["request_text"]),
                           "request_sha256": hashlib.sha256(
                               task["request_text"].encode()).hexdigest()},
            output_summary=lambda value: {
                "category": value.get("category"), "source": value.get("source"),
                "is_ai": value.get("is_ai"), "model": value.get("model")},
            timeout_seconds=(job or {}).get("timeout_seconds") or 60)
        fresh = get_task(conn, owner, task["id"], admin=owner[0] == "platform")
        if fresh and fresh["status"] == "canceled":
            raise InterruptedError("task_canceled")
        extracted = analysis.get("extracted_information") or {}
        category = analysis.get("category") or "Other"
        specialty = tenancy.CATEGORY_TO_SPECIALTY.get(category, "other")
        city = _extract_city(task["request_text"])
        engineering, rfq = _run_tool(
            conn, task["id"], (job or {}).get("id"),
            "engineering_intelligence", "engineering_scope",
            lambda: (_engineering(task["request_text"], category),
                     _rfq_facts(task["request_text"])),
            input_summary={"category": category},
            output_summary=lambda value: {
                "is_engineering": value[0]["is_engineering"],
                "domains": value[0]["domains"],
                "missing_specifications": value[0]["missing_specifications"],
                "contradictions": value[1]["contradictions"]})
        missing = list(extracted.get("missing_information") or [])
        # Contact/name are not needed to plan an authenticated internal task.
        missing = [m for m in missing if m not in
                   ("customer_name", "contact_information", "company")]
        if engineering["is_engineering"] and not city and "location" not in missing:
            missing.append("location")
        citations = _run_tool(
            conn, task["id"], (job or {}).get("id"), "knowledge_retrieval",
            "retrieve_knowledge",
            lambda: retrieve_knowledge(conn, owner, task["request_text"]),
            input_summary={"owner_type": owner[0], "owner_id": owner[1]},
            output_summary=lambda value: {
                "citations": len(value),
                "knowledge_ids": [item["knowledge_id"] for item in value]})
        context = {
            "agent_version": AGENT_VERSION,
            "prompt_version": PROMPT_VERSION,
            "knowledge_citations": citations,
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
        if citations:
            _event(conn, task["id"], "knowledge_retrieval",
                   "knowledge_retrieved",
                   f"{len(citations)} owner-scoped source(s) cited.",
                   {"knowledge_ids": [c["knowledge_id"] for c in citations]})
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
        def _matches():
            merged = {}
            for candidate_specialty in specialties:
                for match in match_providers(
                        conn, specialty=candidate_specialty, city=city, owner=owner):
                    old = merged.get(match["company_id"])
                    if old is None or match["score"] > old["score"]:
                        merged[match["company_id"]] = match
            return sorted(merged.values(),
                          key=lambda x: (-x["score"], x["company_id"]))[:3]
        matches = _run_tool(
            conn, task["id"], (job or {}).get("id"), "provider_matching",
            "match_providers", _matches,
            input_summary={"specialties": specialties, "city": city},
            output_summary=lambda value: {
                "matches": len(value),
                "company_ids": [item["company_id"] for item in value]})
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
    except Exception as exc:  # job runner owns bounded retry/dead-letter
        if isinstance(exc, InterruptedError):
            raise
        if task["status"] not in ("completed", "canceled", "failed"):
            _transition(conn, task, "analyzing", "retry_pending",
                        error=type(exc).__name__)
        _event(conn, task["id"], "orchestrator", "task_attempt_failed",
               "Task attempt failed safely; durable job retry policy applies.",
               {"error_type": type(exc).__name__})
        raise
    return get_task(conn, owner, task["id"], admin=owner[0] == "platform")


def clarify(conn, owner, task_id, text, analyzer, *, defer=False):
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
    digest = hashlib.sha256(combined.encode()).hexdigest()[:16]
    job, _ = enqueue_job(
        conn, task_id, "analyze_task",
        idempotency_key=f"task:{task_id}:analyze:clarify:{digest}",
        payload={"owner_type": owner[0], "owner_id": owner[1],
                 "clarification": True})
    _event(conn, task_id, "orchestrator", "job_queued",
           "Durable clarification analysis job queued.", {"job_id": job["id"]})
    _commit(conn)
    if not defer:
        run_job(conn, analyzer, job_id=job["id"])
    return get_task(conn, owner, task_id, admin=owner[0] == "platform")


def _execute_approved(conn, owner, task, job):
    approval = conn.execute(
        "SELECT * FROM agent_approvals WHERE task_id=? AND action="
        "'execute_internal_workflow'", (task["id"],)).fetchone()
    if not approval or dict(approval)["status"] != "approved":
        raise PermissionError("approval_required")
    if task["status"] == "completed":
        return task
    if task["status"] == "canceled":
        raise InterruptedError("task_canceled")
    if task["status"] == "awaiting_approval":
        _transition(conn, task, "executing", "internal_execution")
    elif task["status"] != "executing":
        raise ValueError("task_not_executable")
    execution = {"external_messages_sent": 0, "payments_made": 0,
                 "internal_action": "workflow_record_created"}
    try:
        if task.get("lead_id"):
            execution["distribution"] = _run_tool(
                conn, task["id"], job["id"], "workflow_execution",
                "distribute_lead",
                lambda: tenancy.distribute_lead(conn, task["lead_id"]),
                input_summary={"lead_id": task["lead_id"]},
                output_summary=lambda value: {
                    "reason": (value or {}).get("reason"),
                    "assigned": len((value or {}).get("assignments") or [])})
        else:
            _run_tool(
                conn, task["id"], job["id"], "workflow_execution",
                "record_internal_workflow", lambda: True,
                input_summary={"lead_id": None},
                output_summary={"recorded": True})
        fresh = get_task(conn, owner, task["id"], admin=owner[0] == "platform")
        if fresh and fresh["status"] == "canceled":
            raise InterruptedError("task_canceled")
        due = datetime.now(timezone.utc) + timedelta(days=2)
        follow_job, _ = enqueue_job(
            conn, task["id"], "follow_up",
            idempotency_key=f"task:{task['id']}:follow-up:1",
            payload={"owner_type": owner[0], "owner_id": owner[1]},
            run_after=due.isoformat(timespec="seconds"), priority=200)
        _run_tool(
            conn, task["id"], job["id"], "follow_up", "schedule_follow_up",
            lambda: follow_job["id"],
            input_summary={"due_at": due.isoformat(timespec="seconds")},
            output_summary=lambda value: {"follow_up_job_id": value})
    except InterruptedError:
        raise
    except Exception as exc:
        _transition(conn, task, "executing", "retry_pending",
                    error=type(exc).__name__)
        _event(conn, task["id"], "workflow_execution", "execution_attempt_failed",
               "Approved execution attempt failed; durable retry applies.",
               {"error_type": type(exc).__name__})
        raise
    result = dict(task.get("result") or {})
    result["execution"] = execution
    result["follow_up"] = {
        "status": "scheduled_internal_review",
        "due_at": due.isoformat(timespec="seconds"),
        "job_id": follow_job["id"],
        "draft": "Review provider responses and update the customer. "
                 "Do not send externally without separate approval."}
    _save_context(conn, task, result=result)
    _event(conn, task["id"], "workflow_execution", "execution_completed",
           "Approved internal workflow executed and verified.",
           {"lead_id": task.get("lead_id"),
            "distribution_reason": (execution.get("distribution") or {}).get("reason")})
    _event(conn, task["id"], "follow_up", "follow_up_scheduled",
           "Internal follow-up job scheduled; no external message sent.",
           {"job_id": follow_job["id"]})
    _transition(conn, task, "completed", "verified")
    return get_task(conn, owner, task["id"], admin=owner[0] == "platform")


def _follow_up(conn, owner, task, job):
    if task["status"] == "canceled":
        raise InterruptedError("task_canceled")
    _run_tool(
        conn, task["id"], job["id"], "follow_up",
        "internal_follow_up_review", lambda: True,
        input_summary={"task_status": task["status"]},
        output_summary={"external_messages_sent": 0, "reviewed": True})
    result = dict(task.get("result") or {})
    follow = dict(result.get("follow_up") or {})
    follow.update(status="reviewed_internal", reviewed_at=_now(),
                  external_messages_sent=0)
    result["follow_up"] = follow
    _save_context(conn, task, result=result)
    _event(conn, task["id"], "follow_up", "follow_up_reviewed",
           "Internal follow-up reviewed; no external message sent.")
    return get_task(conn, owner, task["id"], admin=owner[0] == "platform")


def run_job(conn, analyzer, *, worker_id=None, job_id=None, now=None):
    """Claim and execute one durable job; safe for CLI/cron workers."""
    worker_id = worker_id or f"worker-{uuid.uuid4().hex[:12]}"
    job = claim_job(conn, worker_id, now=now, job_id=job_id)
    if not job:
        return None
    task = get_task(conn, ("platform", 0), job["task_id"], admin=True)
    if not task:
        failed = _fail_job(conn, job, "task_not_found", now=now)
        _commit(conn)
        return {"job": failed, "task": None, "error": "task_not_found"}
    owner = (task["owner_type"], task["owner_id"])
    if job.get("cancel_requested") or task["status"] == "canceled":
        conn.execute(
            "UPDATE agent_jobs SET status='canceled',lease_owner='',"
            "lease_expires_at=NULL,updated_at=? WHERE id=?", (_now(), job["id"]))
        _commit(conn)
        return {"job": get_job(conn, job["id"]), "task": task,
                "error": "canceled"}
    heartbeat_job(conn, job["id"], worker_id)
    try:
        if job["job_type"] == "analyze_task":
            result_task = _advance(conn, owner, task, analyzer, job=job)
        elif job["job_type"] == "execute_approved":
            result_task = _execute_approved(conn, owner, task, job)
        elif job["job_type"] == "follow_up":
            result_task = _follow_up(conn, owner, task, job)
        else:
            raise ValueError(f"unknown_job_type:{job['job_type']}")
    except InterruptedError:
        conn.execute(
            "UPDATE agent_jobs SET status='canceled',lease_owner='',"
            "lease_expires_at=NULL,updated_at=? WHERE id=?", (_now(), job["id"]))
        _commit(conn)
        return {"job": get_job(conn, job["id"]),
                "task": get_task(conn, owner, task["id"],
                                 admin=owner[0] == "platform"),
                "error": "canceled"}
    except Exception as exc:
        failed = _fail_job(conn, job, f"{type(exc).__name__}: {exc}", now=now)
        fresh = get_task(conn, owner, task["id"], admin=owner[0] == "platform")
        if failed["status"] == "dead_letter" and fresh and fresh["status"] not in (
                "completed", "canceled", "failed"):
            _transition(conn, fresh, "failed", "dead_letter",
                        error=type(exc).__name__)
            _event(conn, task["id"], "orchestrator", "task_failed",
                   "Durable job exhausted retries and entered dead letter.",
                   {"job_id": job["id"], "error_type": type(exc).__name__})
        _commit(conn)
        return {"job": failed,
                "task": get_task(conn, owner, task["id"],
                                 admin=owner[0] == "platform"),
                "error": type(exc).__name__}
    _complete_job(conn, job)
    _commit(conn)
    return {"job": get_job(conn, job["id"]),
            "task": get_task(conn, owner, task["id"],
                             admin=owner[0] == "platform"),
            "error": ""}


def decide_approval(conn, owner, task_id, *, approve, actor, analyzer=None,
                    defer=False):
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
    cur = conn.execute(
        "UPDATE agent_approvals SET status=?,decided_by=?,decided_at=? "
        "WHERE id=? AND status='pending'",
        ("approved" if approve else "rejected", actor, _now(), approval["id"]))
    if cur.rowcount != 1:
        return get_task(conn, owner, task_id, admin=owner[0] == "platform")
    _event(conn, task_id, "human_approval",
           "approved" if approve else "rejected",
           "Execution approved by authorized user." if approve
           else "Execution rejected by authorized user.")
    if not approve:
        _cancel_jobs(conn, task_id)
        _transition(conn, task, "canceled", "approval_rejected")
        _commit(conn)
        return get_task(conn, owner, task_id, admin=owner[0] == "platform")
    job, _ = enqueue_job(
        conn, task_id, "execute_approved",
        idempotency_key=f"task:{task_id}:execute:approval:{approval['id']}",
        payload={"owner_type": owner[0], "owner_id": owner[1],
                 "approval_id": approval["id"]})
    _event(conn, task_id, "orchestrator", "job_queued",
           "Durable approved-execution job queued.", {"job_id": job["id"]})
    _commit(conn)
    if not defer:
        if analyzer is None:
            raise ValueError("analyzer_required_for_inline_execution")
        run_job(conn, analyzer, job_id=job["id"])
    return get_task(conn, owner, task_id, admin=owner[0] == "platform")


def cancel(conn, owner, task_id):
    task = get_task(conn, owner, task_id, admin=owner[0] == "platform")
    if not task:
        return None
    if task["status"] in ("completed", "canceled"):
        return task
    conn.execute(
        "UPDATE agent_approvals SET status='canceled',decided_at=? "
        "WHERE task_id=? AND status='pending'", (_now(), task_id))
    _cancel_jobs(conn, task_id)
    _transition(conn, task, "canceled", "canceled_by_owner")
    _event(conn, task_id, "orchestrator", "task_canceled", "Task canceled.")
    _commit(conn)
    return get_task(conn, owner, task_id, admin=owner[0] == "platform")


def _parse_time(value):
    try:
        return datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def operations(conn, *, status="", owner_type="", agent="", error="",
               date_from="", date_to=""):
    """Measured operations view; unknown usage/cost stays explicitly null."""
    clauses, params = [], []
    for column, value in (("t.status", status), ("t.owner_type", owner_type),
                          ("t.error", error)):
        if value:
            clauses.append(f"{column}=?"); params.append(value[:80])
    if date_from:
        clauses.append("t.created_at>=?"); params.append(date_from[:40])
    if date_to:
        clauses.append("t.created_at<=?"); params.append(date_to[:40])
    if agent:
        clauses.append(
            "EXISTS(SELECT 1 FROM agent_events e WHERE e.task_id=t.id "
            "AND e.agent=?)")
        params.append(agent[:80])
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    tasks = [_view(row) for row in conn.execute(
        f"SELECT t.* FROM agent_tasks t{where} ORDER BY t.id DESC LIMIT 500",
        tuple(params)).fetchall()]
    statuses, errors = {}, {}
    for task in tasks:
        statuses[task["status"]] = statuses.get(task["status"], 0) + 1
        if task.get("error"):
            errors[task["error"]] = errors.get(task["error"], 0) + 1
    task_ids = [task["id"] for task in tasks]
    agents = {}
    if task_ids:
        marks = ",".join("?" for _ in task_ids)
        agents = {r["agent"]: r["n"] for r in [dict(x) for x in conn.execute(
            f"SELECT agent,COUNT(*) AS n FROM agent_events "
            f"WHERE task_id IN ({marks}) GROUP BY agent",
            tuple(task_ids)).fetchall()]}
    queue = [dict(row) for row in conn.execute(
        "SELECT a.id,a.task_id,a.action,a.status,a.created_at,t.title,"
        "t.owner_type,t.owner_id,t.status AS task_status "
        "FROM agent_approvals a JOIN agent_tasks t ON t.id=a.task_id "
        "WHERE a.status='pending' ORDER BY a.created_at,a.id LIMIT 100"
    ).fetchall()]
    cutoff = datetime.now(timezone.utc) - timedelta(days=2)
    overdue = sum(
        1 for task in tasks
        if task["status"] not in ("completed", "canceled", "failed")
        and (_parse_time(task["updated_at"]) or cutoff) < cutoff)
    durations = []
    for task in tasks:
        start, end = _parse_time(task["created_at"]), _parse_time(task.get("completed_at"))
        if start and end and end >= start:
            durations.append((end - start).total_seconds())
    job_rows = [dict(row) for row in conn.execute(
        "SELECT status,job_type,attempts,last_error FROM agent_jobs "
        "WHERE task_id IN (%s)" % (",".join("?" for _ in task_ids) or "NULL"),
        tuple(task_ids)).fetchall()] if task_ids else []
    job_statuses, job_types = {}, {}
    for job in job_rows:
        job_statuses[job["status"]] = job_statuses.get(job["status"], 0) + 1
        job_types[job["job_type"]] = job_types.get(job["job_type"], 0) + 1
    tool_rows = [dict(row) for row in conn.execute(
        "SELECT tool_name,status,duration_ms FROM agent_tool_calls "
        "WHERE task_id IN (%s)" % (",".join("?" for _ in task_ids) or "NULL"),
        tuple(task_ids)).fetchall()] if task_ids else []
    tool_statuses, tool_durations = {}, []
    for call in tool_rows:
        key = f"{call['tool_name']}:{call['status']}"
        tool_statuses[key] = tool_statuses.get(key, 0) + 1
        if call.get("duration_ms") is not None:
            tool_durations.append(call["duration_ms"])
    total = len(tasks)
    rate = lambda count: round(count / total, 4) if total else None
    return {
        "agent_version": AGENT_VERSION, "prompt_version": PROMPT_VERSION,
        "filters": {"status": status, "owner_type": owner_type,
                    "agent": agent, "error": error,
                    "date_from": date_from, "date_to": date_to},
        "task_statuses": statuses, "agent_events": agents,
        "job_statuses": job_statuses, "job_types": job_types,
        "tool_call_statuses": tool_statuses,
        "pending_approvals": len(queue), "approval_queue": queue,
        "overdue_tasks": overdue,
        "metrics": {
            "total_tasks": total,
            "completion_rate": rate(statuses.get("completed", 0)),
            "failure_rate": rate(statuses.get("failed", 0)),
            "clarification_rate": rate(statuses.get("clarification_required", 0)),
            "average_attempts": round(
                sum(task["attempts"] for task in tasks) / total, 3) if total else None,
            "average_completion_seconds": round(
                sum(durations) / len(durations), 3) if durations else None,
            "error_categories": errors,
            "queued_jobs": job_statuses.get("queued", 0),
            "retry_scheduled_jobs": job_statuses.get("retry_scheduled", 0),
            "dead_letter_jobs": job_statuses.get("dead_letter", 0),
            "tool_calls": len(tool_rows),
            "tool_failures": sum(
                count for key, count in tool_statuses.items()
                if key.endswith((":failed", ":timeout", ":denied"))),
            "average_tool_duration_ms": round(
                sum(tool_durations) / len(tool_durations), 3)
            if tool_durations else None,
            "token_usage": None, "estimated_ai_cost_sar": None,
            "usage_tracking_status": "not_tracked_by_provider_layer",
        },
        "recent_failures": [
            {key: task[key] for key in
             ("id", "title", "owner_type", "owner_id", "error", "attempts",
              "created_at", "updated_at")}
            for task in tasks if task["status"] == "failed"][:20],
        "recent_tasks": tasks[:20],
    }
