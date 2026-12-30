"""Available-now platform tools: automation, BI, documents, developer keys.

All records are owner-scoped. Company owners only ever see leads assigned
to their company; platform admin sees platform leads. API keys are stored
only as SHA-256 hashes and shown once at creation.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
import zlib
from collections import Counter
from datetime import datetime, timedelta, timezone

MAX_DOCUMENT_BYTES = 2 * 1024 * 1024
MAX_DOCUMENT_CHARS = 120_000
RULE_FIELDS = {"category", "priority", "status", "city", "request_type", "keyword"}
RULE_OPERATORS = {"equals", "contains"}
RULE_ACTIONS = {"notify", "mark_contacted", "add_note"}
API_SCOPES = {"read:summary"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _dict(row):
    return dict(row) if row is not None else None


_READY_KEYS: set[str] = set()
_INIT_LOCK = threading.Lock()


def mark_initialized(key: str) -> None:
    if key:
        _READY_KEYS.add(key)


def init_platform_features(conn, force: bool = False) -> None:
    """Once per process/database for app connections; raw
    connections always run (see tenancy.init_tenancy)."""
    key = getattr(conn, "_schema_key", None)
    if key and not force and key in _READY_KEYS:
        return
    with _INIT_LOCK:
        if key and not force and key in _READY_KEYS:
            return
        _init_platform_features(conn)
        if key:
            _READY_KEYS.add(key)


def _init_platform_features(conn) -> None:
    statements = [
        """CREATE TABLE IF NOT EXISTS automation_rules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_type TEXT NOT NULL, owner_id INTEGER NOT NULL,
        name TEXT NOT NULL, condition_field TEXT NOT NULL,
        condition_operator TEXT NOT NULL, condition_value TEXT NOT NULL,
        action TEXT NOT NULL, action_value TEXT DEFAULT '',
        enabled INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        last_run_at TEXT)""",
        """CREATE TABLE IF NOT EXISTS automation_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        rule_id INTEGER NOT NULL, owner_type TEXT NOT NULL,
        owner_id INTEGER NOT NULL, matched_count INTEGER NOT NULL,
        lead_ids TEXT NOT NULL DEFAULT '[]', detail TEXT DEFAULT '',
        created_at TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS document_analyses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_type TEXT NOT NULL, owner_id INTEGER NOT NULL,
        filename TEXT NOT NULL, content_type TEXT NOT NULL,
        extracted_text TEXT NOT NULL, analysis TEXT NOT NULL,
        source TEXT NOT NULL, is_ai INTEGER NOT NULL,
        created_at TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS developer_api_keys (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_type TEXT NOT NULL, owner_id INTEGER NOT NULL,
        name TEXT NOT NULL, key_prefix TEXT NOT NULL,
        key_hash TEXT NOT NULL UNIQUE, scopes TEXT NOT NULL,
        created_at TEXT NOT NULL, expires_at TEXT,
        last_used_at TEXT, revoked_at TEXT)""",
        "CREATE INDEX IF NOT EXISTS idx_automation_owner ON automation_rules(owner_type, owner_id)",
        "CREATE INDEX IF NOT EXISTS idx_documents_owner ON document_analyses(owner_type, owner_id)",
        "CREATE INDEX IF NOT EXISTS idx_api_keys_owner ON developer_api_keys(owner_type, owner_id)",
    ]
    execute_script = getattr(conn, "execute_script", None)
    if execute_script is not None:
        execute_script(statements)
    else:
        for statement in statements:
            conn.execute(statement)


def owner_for_identity(identity):
    if identity["role"] == "platform_admin":
        return ("platform", 0)
    if identity.get("company_id"):
        return ("company", int(identity["company_id"]))
    return None


def visible_leads(conn, owner):
    owner_type, owner_id = owner
    if owner_type == "platform":
        rows = conn.execute("SELECT l.*, NULL AS assignment_status, "
                            "NULL AS processing_status FROM leads l ORDER BY l.id DESC").fetchall()
    else:
        rows = conn.execute(
            "SELECT l.*, la.status AS assignment_status, "
            "la.processing_status AS processing_status, la.sent_at AS assignment_sent_at, "
            "la.responded_at AS assignment_responded_at "
            "FROM leads l JOIN lead_assignments la ON la.lead_id=l.id "
            "WHERE la.company_id=? ORDER BY l.id DESC", (owner_id,)).fetchall()
    return [_dict(r) for r in rows]


# Automation -------------------------------------------------------------
def create_rule(conn, owner, payload):
    init_platform_features(conn)
    name = str(payload.get("name") or "").strip()[:120]
    field = str(payload.get("condition_field") or "").strip()
    operator = str(payload.get("condition_operator") or "equals").strip()
    value = str(payload.get("condition_value") or "").strip()[:200]
    action = str(payload.get("action") or "").strip()
    action_value = str(payload.get("action_value") or "").strip()[:500]
    if not name or not value or field not in RULE_FIELDS or operator not in RULE_OPERATORS or action not in RULE_ACTIONS:
        raise ValueError("Invalid automation rule")
    if field == "keyword" and operator != "contains":
        raise ValueError("Keyword rules must use contains")
    if action == "add_note" and not action_value:
        raise ValueError("A note is required for add_note")
    now = _now()
    cur = conn.execute(
        "INSERT INTO automation_rules (owner_type,owner_id,name,condition_field,"
        "condition_operator,condition_value,action,action_value,enabled,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,1,?,?)",
        (owner[0], owner[1], name, field, operator, value, action, action_value, now, now))
    return get_rule(conn, owner, cur.lastrowid)


def get_rule(conn, owner, rule_id):
    init_platform_features(conn)
    row = conn.execute("SELECT * FROM automation_rules WHERE id=? AND owner_type=? AND owner_id=?",
                       (rule_id, owner[0], owner[1])).fetchone()
    if not row:
        return None
    rule = _dict(row)
    rule["enabled"] = bool(rule["enabled"])
    return rule


def list_rules(conn, owner):
    init_platform_features(conn)
    rows = conn.execute("SELECT * FROM automation_rules WHERE owner_type=? AND owner_id=? ORDER BY id DESC",
                        owner).fetchall()
    out = []
    for row in rows:
        rule = _dict(row); rule["enabled"] = bool(rule["enabled"]); out.append(rule)
    return out


def set_rule_enabled(conn, owner, rule_id, enabled):
    init_platform_features(conn)
    cur = conn.execute("UPDATE automation_rules SET enabled=?, updated_at=? "
                       "WHERE id=? AND owner_type=? AND owner_id=?",
                       (1 if enabled else 0, _now(), rule_id, owner[0], owner[1]))
    return get_rule(conn, owner, rule_id) if cur.rowcount else None


def delete_rule(conn, owner, rule_id):
    init_platform_features(conn)
    cur = conn.execute("DELETE FROM automation_rules WHERE id=? AND owner_type=? AND owner_id=?",
                       (rule_id, owner[0], owner[1]))
    return bool(cur.rowcount)


def _matches(rule, lead):
    value = rule["condition_value"].strip().lower()
    if rule["condition_field"] == "keyword":
        haystack = " ".join(str(lead.get(k) or "") for k in ("service", "details", "category")).lower()
        return value in haystack
    actual = str(lead.get(rule["condition_field"]) or "").strip().lower()
    return actual == value if rule["condition_operator"] == "equals" else value in actual


def run_rule(conn, owner, rule_id):
    init_platform_features(conn)
    rule = get_rule(conn, owner, rule_id)
    if rule is None:
        return None
    if not rule["enabled"]:
        raise ValueError("Automation rule is disabled")
    matched = [lead for lead in visible_leads(conn, owner) if _matches(rule, lead)]
    now = _now()
    detail_parts = []
    for lead in matched:
        if rule["action"] == "notify" and owner[0] == "company":
            conn.execute(
                "INSERT INTO company_notifications (company_id,lead_id,kind,alert_priority,created_at) "
                "VALUES (?,?,?,?,?) ON CONFLICT (company_id, lead_id, kind) DO NOTHING",
                (owner[1], lead["id"], f"automation_{rule_id}_{int(time.time()*1000)}",
                 1 if lead.get("priority") == "High" else 0, now))
        elif rule["action"] == "mark_contacted" and owner[0] == "company":
            cur = conn.execute(
                "UPDATE lead_assignments SET processing_status='contacted', processing_updated_at=? "
                "WHERE lead_id=? AND company_id=? AND status='accepted' AND processing_status='accepted'",
                (now, lead["id"], owner[1]))
            if cur.rowcount:
                detail_parts.append(f"lead {lead['id']}: contacted")
        elif rule["action"] == "add_note" and owner[0] == "company":
            conn.execute(
                "INSERT INTO assignment_events (lead_id,company_id,event_type,note,created_at) "
                "VALUES (?,?,?,?,?)",
                (lead["id"], owner[1], "automation_note", rule["action_value"], now))
    lead_ids = [lead["id"] for lead in matched]
    cur = conn.execute(
        "INSERT INTO automation_runs (rule_id,owner_type,owner_id,matched_count,lead_ids,detail,created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (rule_id, owner[0], owner[1], len(lead_ids), json.dumps(lead_ids),
         "; ".join(detail_parts), now))
    conn.execute("UPDATE automation_rules SET last_run_at=?, updated_at=? WHERE id=?", (now, now, rule_id))
    return {"run_id": cur.lastrowid, "rule_id": rule_id, "matched_count": len(lead_ids),
            "lead_ids": lead_ids, "action": rule["action"], "created_at": now}


# Business intelligence --------------------------------------------------
def business_intelligence(conn, owner):
    leads = visible_leads(conn, owner)
    def counts(key):
        return dict(Counter(str(lead.get(key) or "Unknown") for lead in leads).most_common())
    by_day = Counter(str(lead.get("created_at") or "")[:10] for lead in leads)
    accepted = sum(1 for lead in leads if lead.get("assignment_status") == "accepted")
    rejected = sum(1 for lead in leads if lead.get("assignment_status") == "rejected")
    completed = sum(1 for lead in leads if lead.get("processing_status") == "completed")
    responded = accepted + rejected
    return {
        "scope": owner[0], "total_requests": len(leads),
        "high_priority": sum(1 for lead in leads if lead.get("priority") == "High"),
        "accepted": accepted, "rejected": rejected, "completed": completed,
        "acceptance_rate": round(accepted * 100 / responded, 1) if responded else None,
        "completion_rate": round(completed * 100 / accepted, 1) if accepted else None,
        "by_status": counts("status"), "by_category": counts("category"),
        "by_city": counts("city"), "by_priority": counts("priority"),
        "by_request_type": counts("request_type"),
        "by_day": dict(sorted(by_day.items())[-30:]),
        "generated_at": _now(),
    }


# Documents --------------------------------------------------------------
def _pdf_text(data: bytes) -> str:
    """Extract text from simple text-based PDFs using only the stdlib."""
    chunks = []
    for match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, re.S):
        stream = match.group(1)
        try:
            stream = zlib.decompress(stream)
        except Exception:
            pass
        # Literal strings shown with Tj / TJ / ' / ".
        for literal in re.findall(rb"\((?:\\.|[^\\)])*\)\s*(?:Tj|'|\")", stream):
            chunks.append(_pdf_literal(literal))
        for array in re.findall(rb"\[(.*?)\]\s*TJ", stream, re.S):
            parts = [_pdf_literal(x) for x in re.findall(rb"\((?:\\.|[^\\)])*\)", array)]
            if parts:
                chunks.append("".join(parts))
        for hexs in re.findall(rb"<([0-9A-Fa-f\s]{4,})>\s*Tj", stream):
            try:
                raw = bytes.fromhex(re.sub(rb"\s+", b"", hexs).decode())
                chunks.append(raw.decode("utf-16-be", errors="ignore").strip("\x00"))
            except Exception:
                pass
    return "\n".join(c.strip() for c in chunks if c and c.strip()).strip()


def _pdf_literal(raw: bytes) -> str:
    inner = raw[1:raw.rfind(b")")]
    inner = inner.replace(rb"\(", b"(").replace(rb"\)", b")").replace(rb"\\", b"\\")
    inner = re.sub(rb"\\[nrtbf]", b" ", inner)
    for encoding in ("utf-8", "cp1256", "latin-1"):
        try:
            return inner.decode(encoding)
        except Exception:
            continue
    return ""


def extract_document(filename: str, content_type: str, data: bytes) -> str:
    if len(data) > MAX_DOCUMENT_BYTES:
        raise ValueError("Document exceeds the 2 MB limit")
    name = (filename or "").lower()
    if data.startswith(b"%PDF-") or name.endswith(".pdf"):
        text = _pdf_text(data)
        if not text:
            raise ValueError("No extractable text was found in this PDF; scanned PDFs need OCR, which is not enabled")
    elif name.endswith((".txt", ".md")) or (content_type or "").startswith("text/"):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1256")
    else:
        raise ValueError("Only TXT, Markdown, and text-based PDF files are supported")
    text = text.replace("\x00", "").strip()
    if not text:
        raise ValueError("Document is empty")
    return text[:MAX_DOCUMENT_CHARS]


def save_document(conn, owner, filename, content_type, text, analysis):
    init_platform_features(conn)
    safe_name = re.sub(r"[^A-Za-z0-9._\- ]+", "_", filename or "document")[:160]
    cur = conn.execute(
        "INSERT INTO document_analyses (owner_type,owner_id,filename,content_type,extracted_text,analysis,source,is_ai,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (owner[0], owner[1], safe_name, content_type or "", text,
         json.dumps(analysis, ensure_ascii=False), analysis.get("source", "fallback_keyword"),
         1 if analysis.get("is_ai") else 0, _now()))
    return get_document(conn, owner, cur.lastrowid)


def get_document(conn, owner, document_id):
    init_platform_features(conn)
    row = conn.execute("SELECT * FROM document_analyses WHERE id=? AND owner_type=? AND owner_id=?",
                       (document_id, owner[0], owner[1])).fetchone()
    if not row:
        return None
    doc = _dict(row); doc["analysis"] = json.loads(doc["analysis"]); doc["is_ai"] = bool(doc["is_ai"])
    return doc


def list_documents(conn, owner):
    init_platform_features(conn)
    rows = conn.execute(
        "SELECT id,filename,content_type,analysis,source,is_ai,created_at "
        "FROM document_analyses WHERE owner_type=? AND owner_id=? ORDER BY id DESC LIMIT 100",
        owner).fetchall()
    out = []
    for row in rows:
        doc = _dict(row); doc["analysis"] = json.loads(doc["analysis"]); doc["is_ai"] = bool(doc["is_ai"])
        out.append(doc)
    return out


def delete_document(conn, owner, document_id):
    init_platform_features(conn)
    cur = conn.execute("DELETE FROM document_analyses WHERE id=? AND owner_type=? AND owner_id=?",
                       (document_id, owner[0], owner[1]))
    return bool(cur.rowcount)


# Developer API keys -----------------------------------------------------
def create_api_key(conn, owner, name, scopes=None, expires_days=90):
    init_platform_features(conn)
    name = str(name or "").strip()[:120]
    scopes = list(scopes or ["read:summary"])
    if not name or not scopes or any(scope not in API_SCOPES for scope in scopes):
        raise ValueError("Invalid API key name or scopes")
    try:
        expires_days = int(expires_days)
    except Exception:
        raise ValueError("Invalid expiry")
    if expires_days < 1 or expires_days > 365:
        raise ValueError("Expiry must be between 1 and 365 days")
    active = conn.execute(
        "SELECT COUNT(*) AS c FROM developer_api_keys WHERE owner_type=? AND owner_id=? AND revoked_at IS NULL",
        owner).fetchone()["c"]
    if active >= 10:
        raise ValueError("Maximum of 10 active API keys")
    raw = "sbai_" + secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    expires = (now + timedelta(days=expires_days)).isoformat(timespec="seconds")
    cur = conn.execute(
        "INSERT INTO developer_api_keys (owner_type,owner_id,name,key_prefix,key_hash,scopes,created_at,expires_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (owner[0], owner[1], name, raw[:13], hashlib.sha256(raw.encode()).hexdigest(),
         json.dumps(scopes), now.isoformat(timespec="seconds"), expires))
    return {"id": cur.lastrowid, "name": name, "api_key": raw,
            "key_prefix": raw[:13], "scopes": scopes, "expires_at": expires,
            "warning": "Copy this key now; it will not be shown again."}


def list_api_keys(conn, owner):
    init_platform_features(conn)
    rows = conn.execute(
        "SELECT id,name,key_prefix,scopes,created_at,expires_at,last_used_at,revoked_at "
        "FROM developer_api_keys WHERE owner_type=? AND owner_id=? ORDER BY id DESC", owner).fetchall()
    out = []
    for row in rows:
        item = _dict(row); item["scopes"] = json.loads(item["scopes"]); out.append(item)
    return out


def revoke_api_key(conn, owner, key_id):
    init_platform_features(conn)
    cur = conn.execute(
        "UPDATE developer_api_keys SET revoked_at=? WHERE id=? AND owner_type=? AND owner_id=? AND revoked_at IS NULL",
        (_now(), key_id, owner[0], owner[1]))
    return bool(cur.rowcount)


def authenticate_api_key(conn, raw_key):
    init_platform_features(conn)
    raw_key = str(raw_key or "").strip()
    if not raw_key.startswith("sbai_") or len(raw_key) > 200:
        return None
    row = conn.execute("SELECT * FROM developer_api_keys WHERE key_hash=?",
                       (hashlib.sha256(raw_key.encode()).hexdigest(),)).fetchone()
    if not row:
        return None
    key = _dict(row)
    if key.get("revoked_at"):
        return None
    if key.get("expires_at") and key["expires_at"] <= _now():
        return None
    conn.execute("UPDATE developer_api_keys SET last_used_at=? WHERE id=?", (_now(), key["id"]))
    key["scopes"] = json.loads(key["scopes"])
    return key
