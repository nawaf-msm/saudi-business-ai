"""Platform Operations Orchestrator (additive, approval-gated).

Agents observe, recommend and prepare. They never charge, refund, delete
accounts, change permissions or send external messages. Level-4 actions
always require an explicit human decision recorded outside this module.
All summaries are redacted; unknown AI usage/cost stays None.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import datetime, timedelta, timezone

VERSION = "platform-ops-1.0.0"
AUTONOMY = {0: "observe", 1: "recommend", 2: "prepare",
            3: "execute_approved", 4: "restricted_human_only"}
AGENTS = {
    "platform_supervisor": {
        "name_ar": "مشرف المنصة", "name_en": "Platform Supervisor",
        "responsibility": "Health, exceptions, management summaries, escalation",
        "tools": ["read_health", "read_operations", "recommend_action"],
        "max_autonomy": 2},
    "customer_operations": {
        "name_ar": "عمليات العملاء", "name_en": "Customer Operations",
        "responsibility": "Incomplete/stalled requests and clarification readiness",
        "tools": ["read_requests", "recommend_action"], "max_autonomy": 2},
    "provider_operations": {
        "name_ar": "عمليات المزودين", "name_en": "Provider Operations",
        "responsibility": "Onboarding gaps, verification flags, verified matching",
        "tools": ["read_providers", "recommend_action"], "max_autonomy": 2},
    "request_project": {
        "name_ar": "الطلبات والمشاريع", "name_en": "Request & Project",
        "responsibility": "Request analysis, stages, overdue and inconsistencies",
        "tools": ["read_requests", "read_tasks", "recommend_action"],
        "max_autonomy": 2},
    "workflow_automation": {
        "name_ar": "سير العمل والأتمتة", "name_en": "Workflow & Automation",
        "responsibility": "Approved internal jobs, retries and failure escalation",
        "tools": ["read_jobs", "run_approved_job"], "max_autonomy": 3},
    "quality_compliance": {
        "name_ar": "الجودة والامتثال", "name_en": "Quality & Compliance",
        "responsibility": "Approval completeness and audit findings",
        "tools": ["read_audit", "recommend_action"], "max_autonomy": 1},
    "knowledge_documentation": {
        "name_ar": "المعرفة والتوثيق", "name_en": "Knowledge & Documentation",
        "responsibility": "Owner-isolated knowledge freshness and evidence",
        "tools": ["read_knowledge_metadata", "recommend_action"],
        "max_autonomy": 1},
    "finance_assistant": {
        "name_ar": "مساعد العمليات المالية", "name_en": "Finance Operations Assistant",
        "responsibility": "Read-only subscription/billing inconsistency flags",
        "tools": ["read_billing_summary"], "max_autonomy": 1},
}
EVENT_ROUTING = {
    "customer_registered": "customer_operations",
    "provider_registered": "provider_operations",
    "business_request_created": "request_project",
    "missing_information": "customer_operations",
    "request_status_changed": "request_project",
    "approval_submitted": "quality_compliance",
    "approval_rejected": "quality_compliance",
    "task_failed": "workflow_automation",
    "provider_verification_updated": "provider_operations",
    "subscription_state_changed": "finance_assistant",
    "scheduled_followup": "workflow_automation",
    "operational_exception": "platform_supervisor",
    "knowledge_updated": "knowledge_documentation",
}
_RECOMMENDATIONS = {
    "customer_registered": "Review onboarding completeness; no external message sent.",
    "provider_registered": "Check specialization, coverage and verification documents.",
    "business_request_created": "Analyze requirements and missing information before routing.",
    "missing_information": "Prepare clarification questions for human review.",
    "request_status_changed": "Verify the next owner and deadline are explicit.",
    "approval_submitted": "Human review required before any sensitive execution.",
    "approval_rejected": "Record the reason and prepare a revised proposal if needed.",
    "task_failed": "Inspect retry/dead-letter state; do not bypass approval gates.",
    "provider_verification_updated": "Confirm verified data before provider matching.",
    "subscription_state_changed": "Read-only billing review; no charge/refund/entitlement change.",
    "scheduled_followup": "Run only the approved internal follow-up job.",
    "operational_exception": "Escalate to the owner with evidence and impact.",
    "knowledge_updated": "Check source, freshness and owner isolation.",
}
_SECRET = re.compile(r"(?i)(api[_-]?key|token|secret|password|authorization)\s*[:=]\s*\S+")
_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<!\d)(?:\+?966|0)?5\d{8}(?!\d)")
_READY = set()
_LOCK = threading.Lock()


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def redact(value, limit=500):
    text = _SECRET.sub(r"\1=[redacted]", str(value or ""))
    text = _EMAIL.sub("[email]", text)
    text = _PHONE.sub("[phone]", text)
    return text[:limit]


def mark_initialized(key):
    if key:
        _READY.add(key)


def init_platform_ops(conn, force=False):
    key = getattr(conn, "_schema_key", None)
    if key and not force and key in _READY:
        return
    with _LOCK:
        if key and not force and key in _READY:
            return
        statements = [
            """CREATE TABLE IF NOT EXISTS platform_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_key TEXT NOT NULL UNIQUE, event_type TEXT NOT NULL,
            entity_type TEXT NOT NULL DEFAULT '', entity_id TEXT NOT NULL DEFAULT '',
            agent TEXT NOT NULL, autonomy_level INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'recommended',
            summary TEXT NOT NULL DEFAULT '', recommendation TEXT NOT NULL DEFAULT '',
            payload_json TEXT NOT NULL DEFAULT '{}', actor TEXT NOT NULL DEFAULT 'system',
            created_at TEXT NOT NULL, processed_at TEXT)""",
            "CREATE INDEX IF NOT EXISTS idx_platform_events_status ON platform_events(status, created_at)",
            "CREATE INDEX IF NOT EXISTS idx_platform_events_agent ON platform_events(agent, created_at)",
            """CREATE TABLE IF NOT EXISTS agent_controls (
            agent TEXT PRIMARY KEY, paused INTEGER NOT NULL DEFAULT 0,
            autonomy_level INTEGER NOT NULL DEFAULT 1,
            disabled_tools_json TEXT NOT NULL DEFAULT '[]',
            updated_by TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL)""",
            """CREATE TABLE IF NOT EXISTS platform_ops_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL,
            agent TEXT NOT NULL DEFAULT '', action TEXT NOT NULL,
            before_json TEXT NOT NULL DEFAULT '{}',
            after_json TEXT NOT NULL DEFAULT '{}',
            result TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)""",
        ]
        script = getattr(conn, "execute_script", None)
        if script:
            script(statements)
        else:
            for statement in statements:
                conn.execute(statement)
        if key:
            _READY.add(key)


def _control(conn, agent):
    row = conn.execute(
        "SELECT * FROM agent_controls WHERE agent=?", (agent,)).fetchone()
    spec = AGENTS[agent]
    if not row:
        return {"agent": agent, "paused": False,
                "autonomy_level": min(1, spec["max_autonomy"]),
                "disabled_tools": [], "updated_by": "", "updated_at": None}
    row = dict(row)
    return {"agent": agent, "paused": bool(row["paused"]),
            "autonomy_level": min(int(row["autonomy_level"]), spec["max_autonomy"]),
            "disabled_tools": json.loads(row["disabled_tools_json"] or "[]"),
            "updated_by": row["updated_by"], "updated_at": row["updated_at"]}


def controls(conn):
    init_platform_ops(conn)
    return [{**AGENTS[name], "agent": name, **_control(conn, name)}
            for name in AGENTS]


def set_control(conn, agent, *, paused=None, autonomy_level=None,
                disabled_tools=None, actor="platform_admin"):
    init_platform_ops(conn)
    if agent not in AGENTS:
        raise ValueError("unknown_agent")
    before = _control(conn, agent)
    level = before["autonomy_level"] if autonomy_level is None else int(autonomy_level)
    if level < 0 or level > AGENTS[agent]["max_autonomy"]:
        raise ValueError("autonomy_exceeds_agent_limit")
    tools = before["disabled_tools"] if disabled_tools is None else list(disabled_tools)
    unknown = [t for t in tools if t not in AGENTS[agent]["tools"]]
    if unknown:
        raise ValueError("unknown_tool")
    paused_value = before["paused"] if paused is None else bool(paused)
    now = _now()
    conn.execute(
        "INSERT INTO agent_controls(agent,paused,autonomy_level,disabled_tools_json,"
        "updated_by,updated_at) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(agent) DO UPDATE SET paused=excluded.paused,"
        "autonomy_level=excluded.autonomy_level,"
        "disabled_tools_json=excluded.disabled_tools_json,"
        "updated_by=excluded.updated_by,updated_at=excluded.updated_at",
        (agent, int(paused_value), level, json.dumps(tools), actor, now))
    after = _control(conn, agent)
    conn.execute(
        "INSERT INTO platform_ops_audit(actor,agent,action,before_json,after_json,"
        "result,created_at) VALUES(?,?,?,?,?,?,?)",
        (actor, agent, "set_control", json.dumps(before), json.dumps(after),
         "recorded", now))
    return after


def record_event(conn, event_type, *, entity_type="", entity_id="",
                 summary="", payload=None, idempotency_key=None,
                 actor="system"):
    """Validate, route and deduplicate one operational event.

    This records a recommendation/preparation only. It performs no
    external, financial or destructive action.
    """
    init_platform_ops(conn)
    if event_type not in EVENT_ROUTING:
        raise ValueError("unknown_event_type")
    agent = EVENT_ROUTING[event_type]
    control = _control(conn, agent)
    safe_payload = {}
    for key, value in (payload or {}).items():
        if re.search(r"(?i)key|token|secret|password|authorization", str(key)):
            continue
        safe_payload[str(key)[:60]] = redact(value, 200)
    key_source = idempotency_key or (
        f"{event_type}:{entity_type}:{entity_id}:{redact(summary, 200)}")
    event_key = hashlib.sha256(str(key_source).encode()).hexdigest()
    existing = conn.execute(
        "SELECT * FROM platform_events WHERE event_key=?", (event_key,)).fetchone()
    if existing:
        return {**dict(existing), "deduplicated": True}
    status = "paused" if control["paused"] else (
        "observed" if control["autonomy_level"] == 0 else "recommended")
    now = _now()
    cur = conn.execute(
        "INSERT INTO platform_events(event_key,event_type,entity_type,entity_id,"
        "agent,autonomy_level,status,summary,recommendation,payload_json,actor,"
        "created_at,processed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (event_key, event_type, str(entity_type)[:60], str(entity_id)[:80],
         agent, control["autonomy_level"], status, redact(summary),
         _RECOMMENDATIONS[event_type], json.dumps(safe_payload),
         redact(actor, 80), now, now))
    row = conn.execute("SELECT * FROM platform_events WHERE id=?",
                       (cur.lastrowid,)).fetchone()
    return {**dict(row), "deduplicated": False}


def _count(conn, sql, params=()):
    try:
        row = conn.execute(sql, params).fetchone()
        return int(dict(row)["n"]) if row else 0
    except Exception:
        return None


def _group(conn, table, column):
    try:
        rows = conn.execute(
            f"SELECT {column} AS k, COUNT(*) AS n FROM {table} GROUP BY {column}"
        ).fetchall()
        return {str(dict(r)["k"]): int(dict(r)["n"]) for r in rows}
    except Exception:
        return {}


def snapshot(conn):
    init_platform_ops(conn)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    events = [dict(r) for r in conn.execute(
        "SELECT id,event_type,entity_type,entity_id,agent,autonomy_level,status,"
        "summary,recommendation,actor,created_at FROM platform_events "
        "ORDER BY id DESC LIMIT 100").fetchall()]
    audit = [dict(r) for r in conn.execute(
        "SELECT id,actor,agent,action,result,created_at FROM platform_ops_audit "
        "ORDER BY id DESC LIMIT 50").fetchall()]
    alerts = []
    dead = _count(conn, "SELECT COUNT(*) AS n FROM agent_jobs WHERE status='dead_letter'")
    failed = _count(conn, "SELECT COUNT(*) AS n FROM agent_tasks WHERE status='failed'")
    approvals = _count(conn, "SELECT COUNT(*) AS n FROM agent_approvals WHERE status='pending'")
    if dead:
        alerts.append({"severity": "high", "code": "dead_letter_jobs", "count": dead})
    if failed:
        alerts.append({"severity": "medium", "code": "failed_agent_tasks", "count": failed})
    if approvals:
        alerts.append({"severity": "info", "code": "pending_approvals", "count": approvals})
    return {
        "version": VERSION,
        "autonomy_levels": AUTONOMY,
        "agents": controls(conn),
        "events": events,
        "event_statuses": _group(conn, "platform_events", "status"),
        "alerts": alerts,
        "audit": audit,
        "measured": {
            "leads": _count(conn, "SELECT COUNT(*) AS n FROM leads"),
            "companies": _count(conn, "SELECT COUNT(*) AS n FROM companies"),
            "customers": _count(conn, "SELECT COUNT(*) AS n FROM customers"),
            "agent_tasks": _group(conn, "agent_tasks", "status"),
            "agent_jobs": _group(conn, "agent_jobs", "status"),
            "tool_calls": _group(conn, "agent_tool_calls", "status"),
            "pending_approvals": approvals,
            "stalled_agent_tasks": _count(
                conn,
                "SELECT COUNT(*) AS n FROM agent_tasks WHERE status NOT IN "
                "('completed','canceled','failed') AND updated_at<?", (cutoff,)),
            "subscriptions": _group(conn, "company_subscriptions", "status"),
            "invoices": _group(conn, "invoices", "status"),
            "knowledge_items": _count(conn, "SELECT COUNT(*) AS n FROM agent_knowledge"),
        },
        "ai_usage": {"tokens": None, "estimated_cost_sar": None,
                     "reason": "No reliable provider usage accounting is configured."},
        "guardrails": [
            "No agent charges, refunds, deletes accounts or changes permissions.",
            "Level 4 actions require explicit human authorization.",
            "External messages are not sent by platform operations agents.",
            "Finance access is read-only summary only.",
        ],
    }
