"""Multi-company foundation for Saudi Business AI (Phase 2).

Owns the tenant schema (companies, users, specialties, cities,
assignments), password hashing, and the lead-distribution rules.
Works over the app's Conn wrapper on both SQLite (local) and
PostgreSQL (production). No payment/subscription billing here:
subscription fields only gate distribution eligibility.
"""
from __future__ import annotations

import base64
import hashlib
import json
import statistics
import hmac
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone

CONSENT_TEXT_VERSION = "v1"
CONSENT_TEXT_AR = (
    "أوافق على مشاركة اسمي ورقم جوالي وتفاصيل طلبي مع الشركات مقدمة "
    "الخدمة المناسبة لتخصص الطلب ومدينتي، ليتواصلوا معي بشأن تقديم "
    "الخدمة. أفهم أن الخدمة مجانية لي، وأن لي حق طلب حذف بياناتي في أي وقت."
)
CONSENT_TEXTS = {
    "ar": CONSENT_TEXT_AR,
    "en": ("I agree to share my name, mobile number and request details "
           "with service companies matching my request specialty and city, "
           "so they can contact me about providing the service. I understand "
           "the service is free for me and I may request deletion of my "
           "data at any time."),
    "zh": ("我同意将我的姓名、手机号码和请求详情分享给与我的请求专业和城市"
           "匹配的服务公司，以便他们就提供服务与我联系。我理解该服务对我免费，"
           "并且我可以随时要求删除我的数据。"),
}

# Approved specialties (Phase 1). "other" requires manual review
# before any automatic distribution.
SPECIALTIES = [
    ("telecom-networks", "الاتصالات والشبكات", "Telecommunications & Networks", 0),
    ("technical-support", "الدعم الفني", "Technical Support", 0),
    ("security-surveillance", "الأمن والمراقبة", "Security & Surveillance", 0),
    ("automation-smart", "الأتمتة والأنظمة الذكية", "Automation & Smart Systems", 0),
    ("maintenance-operations", "الصيانة والتشغيل", "Maintenance & Operations", 0),
    ("contracting-infrastructure", "المقاولات والبنية التحتية", "Contracting & Infrastructure", 0),
    ("billing-admin", "الفوترة والخدمات الإدارية", "Billing & Administrative Services", 0),
    ("other", "أخرى", "Other", 1),
]

# Approved launch cities. "all-kingdom" covers every city.
CITIES = [
    ("riyadh", "الرياض", 0), ("jeddah", "جدة", 0), ("makkah", "مكة", 0),
    ("madinah", "المدينة المنورة", 0), ("dammam", "الدمام", 0),
    ("khobar", "الخبر", 0), ("dhahran", "الظهران", 0), ("jubail", "الجبيل", 0),
    ("abha", "أبها", 0), ("khamis-mushait", "خميس مشيط", 0),
    ("yanbu", "ينبع", 0), ("tabuk", "تبوك", 0), ("hail", "حائل", 0),
    ("qassim", "القصيم", 0), ("ahsa", "الأحساء", 0), ("taif", "الطائف", 0),
    ("jazan", "جازان", 0), ("najran", "نجران", 0), ("baha", "الباحة", 0),
    ("jouf", "الجوف", 0), ("northern-borders", "الحدود الشمالية", 0),
    ("all-kingdom", "كل المملكة", 1),
]

# AI analysis category -> specialty slug.
CATEGORY_TO_SPECIALTY = {
    "Telecommunications": "telecom-networks",
    "Networking": "telecom-networks",
    "Technical Support": "technical-support",
    "Security & Surveillance": "security-surveillance",
    "Automation": "automation-smart",
    "Maintenance": "maintenance-operations",
    "Construction": "contracting-infrastructure",
    "Billing": "billing-admin",
    "Other": "other",
}

MAX_ASSIGNMENTS = 3
ELIGIBLE_SUBSCRIPTIONS = ("active", "trial")
# Phase 9 review: the payment provider's native subscription status
# is stored separately (companies.provider_subscription_status) from
# the internal subscription_status that gates routing. Eligibility
# per provider status:
#   initiated: no new access is granted; routing only while a
#     previously paid period still remains.
#   trialing: eligible until the trial/period end.
#   active: eligible until the period end, and only once the
#     current billing cycle was actually collected.
#   past_due: NOT fully paid; not eligible except during an
#     admin-approved grace period (grace_until).
#   paused: not eligible.
#   canceled: renewal cancelled; eligible until the paid period
#     ends, then not eligible.
#   expired: not eligible.
PROVIDER_SUBSCRIPTION_STATUSES = (
    "initiated", "trialing", "active", "past_due", "paused",
    "canceled", "expired")
PROVIDER_ELIGIBILITY = {
    "initiated": "no_new_access_unless_paid_period_remains",
    "trialing": "eligible_until_trial_end",
    "active": "eligible_until_period_end_if_cycle_collected",
    "past_due": "not_eligible_except_admin_approved_grace",
    "paused": "not_eligible",
    "canceled": "eligible_until_paid_period_end",
    "expired": "not_eligible",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --- Passwords -------------------------------------------------------

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return "pbkdf2_sha256$200000${}${}".format(
        base64.b64encode(salt).decode(), base64.b64encode(digest).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, iterations, salt_b64, hash_b64 = stored.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode(),
            base64.b64decode(salt_b64), int(iterations))
        return hmac.compare_digest(
            base64.b64encode(digest).decode(), hash_b64)
    except (ValueError, TypeError):
        return False


# --- Schema ----------------------------------------------------------

_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS companies (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        subscription_status TEXT NOT NULL DEFAULT 'trial',
        subscription_expires_at TEXT,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS customers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        email TEXT NOT NULL UNIQUE,
        phone TEXT NOT NULL DEFAULT '',
        password_hash TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        updated_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER REFERENCES companies(id),
        email TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'company',
        is_active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS specialties (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        slug TEXT NOT NULL UNIQUE,
        name_ar TEXT NOT NULL,
        name_en TEXT NOT NULL DEFAULT '',
        requires_review INTEGER NOT NULL DEFAULT 0,
        is_active INTEGER NOT NULL DEFAULT 1,
        sort INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS cities (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        slug TEXT NOT NULL UNIQUE,
        name_ar TEXT NOT NULL,
        is_nationwide INTEGER NOT NULL DEFAULT 0,
        is_active INTEGER NOT NULL DEFAULT 1,
        sort INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS company_specialties (
        company_id INTEGER NOT NULL REFERENCES companies(id),
        specialty_id INTEGER NOT NULL REFERENCES specialties(id),
        PRIMARY KEY (company_id, specialty_id)
    )""",
    """CREATE TABLE IF NOT EXISTS company_cities (
        company_id INTEGER NOT NULL REFERENCES companies(id),
        city_id INTEGER NOT NULL REFERENCES cities(id),
        PRIMARY KEY (company_id, city_id)
    )""",
    """CREATE TABLE IF NOT EXISTS lead_assignments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lead_id INTEGER NOT NULL REFERENCES leads(id),
        company_id INTEGER NOT NULL REFERENCES companies(id),
        status TEXT NOT NULL DEFAULT 'sent',
        sent_at TEXT NOT NULL,
        responded_at TEXT,
        UNIQUE (lead_id, company_id)
    )""",
    # Phase 6: timestamped history of every assignment status change.
    """CREATE TABLE IF NOT EXISTS assignment_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lead_id INTEGER NOT NULL REFERENCES leads(id),
        company_id INTEGER NOT NULL REFERENCES companies(id),
        event_type TEXT NOT NULL,
        from_status TEXT DEFAULT '',
        to_status TEXT DEFAULT '',
        note TEXT DEFAULT '',
        created_at TEXT NOT NULL
    )""",
    # Phase 7: platform-admin audit log (every important admin action).
    """CREATE TABLE IF NOT EXISTS admin_audit_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        actor TEXT NOT NULL DEFAULT 'platform_admin',
        action TEXT NOT NULL,
        entity_type TEXT NOT NULL DEFAULT '',
        entity_id INTEGER,
        details TEXT DEFAULT '',
        created_at TEXT NOT NULL
    )""",
    # Phase 7: subscription plan catalogue prepared for Phase 8.
    # No prices/payment here; price stays NULL until approved.
    """CREATE TABLE IF NOT EXISTS subscription_plans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT NOT NULL UNIQUE,
        name_ar TEXT NOT NULL,
        name_en TEXT NOT NULL DEFAULT '',
        name_zh TEXT NOT NULL DEFAULT '',
        duration_days INTEGER,
        price_sar REAL,
        is_active INTEGER NOT NULL DEFAULT 1,
        sort INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    )""",
    # Phase 8: subscription change history (every manual operation,
    # with the admin who performed it and its reason).
    """CREATE TABLE IF NOT EXISTS company_subscriptions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL REFERENCES companies(id),
        plan_code TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT '',
        action TEXT NOT NULL DEFAULT '',
        started_at TEXT,
        expires_at TEXT,
        reason TEXT DEFAULT '',
        actor TEXT NOT NULL DEFAULT 'platform_admin',
        created_at TEXT NOT NULL
    )""",
    # Phase 8: manual invoices/payments register only. No gateway,
    # no real financial operation; recording is administrative.
    """CREATE TABLE IF NOT EXISTS invoices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        invoice_number TEXT NOT NULL UNIQUE,
        company_id INTEGER NOT NULL REFERENCES companies(id),
        plan_code TEXT NOT NULL DEFAULT '',
        amount REAL NOT NULL DEFAULT 0,
        currency TEXT NOT NULL DEFAULT 'SAR',
        issued_at TEXT NOT NULL,
        due_at TEXT,
        status TEXT NOT NULL DEFAULT 'draft',
        payment_method TEXT DEFAULT '',
        payment_reference TEXT DEFAULT '',
        paid_at TEXT,
        recorded_by TEXT NOT NULL DEFAULT 'platform_admin',
        notes TEXT DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT
    )""",
    # Phase 9 review: external (Moyasar) plan versions. An external
    # plan id is bound to a fixed price + period; changing price or
    # duration requires a NEW external plan version. Old versions
    # and the subscriptions on them are retained, never rewritten.
    """CREATE TABLE IF NOT EXISTS provider_plan_versions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        plan_code TEXT NOT NULL,
        billing_period TEXT NOT NULL,
        provider TEXT NOT NULL DEFAULT 'moyasar',
        provider_plan_id TEXT NOT NULL,
        price_halalas INTEGER,
        duration_days INTEGER,
        is_current INTEGER NOT NULL DEFAULT 1,
        created_by TEXT NOT NULL DEFAULT 'platform_admin',
        created_at TEXT NOT NULL,
        retired_at TEXT,
        UNIQUE (plan_code, billing_period, provider_plan_id)
    )""",
    # Phase 6: in-dashboard notifications (no paid service). One
    # new-request notification per assignment, urgent flagged.
    """CREATE TABLE IF NOT EXISTS company_notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL REFERENCES companies(id),
        lead_id INTEGER NOT NULL REFERENCES leads(id),
        kind TEXT NOT NULL DEFAULT 'new_request',
        alert_priority INTEGER NOT NULL DEFAULT 0,
        is_read INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        read_at TEXT,
        UNIQUE (company_id, lead_id, kind)
    )""",
]

_LEAD_COLUMNS = {
    "city": "TEXT DEFAULT ''",
    "consent_given": "INTEGER DEFAULT 0",
    "consent_at": "TEXT",
    "consent_text_version": "TEXT DEFAULT ''",
    "consent_text": "TEXT DEFAULT ''",
    "request_type": "TEXT DEFAULT 'service'",
    "target_company_id": "INTEGER",
    # Phase 5: specialty chosen by platform admin after manual review
    # of an "other" request; distribution then follows normal rules.
    "distribution_specialty": "TEXT DEFAULT ''",
    # Phase 5 gap fix: persisted routing outcome so the customer
    # summary and platform-admin board show a clear status + reason,
    # including "saved, no matching company" (never silently lost).
    "distribution_status": "TEXT DEFAULT ''",
    "distribution_reason": "TEXT DEFAULT ''",
    # Phase 10: optional customer account owning the request. NULL
    # for anonymous requests; tracking is scoped to this id only.
    "customer_id": "INTEGER",
}

# Phase 5: assignment receipt + urgent-alert flag (additive).
_ASSIGNMENT_COLUMNS = {
    "received_at": "TEXT",
    "alert_priority": "INTEGER DEFAULT 0",
    # Phase 6: processing lifecycle after acceptance + reject reason.
    "processing_status": "TEXT DEFAULT ''",
    "processing_updated_at": "TEXT",
    "rejection_reason": "TEXT DEFAULT ''",
}

# Processing lifecycle after explicit acceptance. Logical sequence
# only: accepted -> contacted -> in_progress -> completed, with
# "unable" reachable once work/contact was attempted. Completed and
# unable are terminal; no backward or skipping transitions.
PROCESSING_TRANSITIONS = {
    "accepted": ("contacted",),
    "contacted": ("in_progress", "unable"),
    "in_progress": ("completed", "unable"),
    "completed": (),
    "unable": (),
}
PROCESSING_STATUSES = tuple(PROCESSING_TRANSITIONS)

# Phase 3: company profile columns (additive migration only).
_COMPANY_COLUMNS = {
    "email": "TEXT DEFAULT ''",
    "phone": "TEXT DEFAULT ''",
    "bio": "TEXT DEFAULT ''",
    "approved_at": "TEXT",
    "updated_at": "TEXT",
    # Phase 7: subscription window + plan (manual admin management;
    # payment gateway is Phase 8+, not here).
    "subscription_started_at": "TEXT",
    "subscription_plan": "TEXT DEFAULT 'trial'",
}

SUBSCRIPTION_STATUSES = ("trial", "active", "expired", "suspended",
                         "paused", "cancelled", "past_due")
INVOICE_STATUSES = ("draft", "due", "paid", "overdue", "cancelled")
# Phase 8 plan fields (additive). Approved launch values are seeded
# below; VAT treatment remains explicitly undecided.
_PLAN_COLUMNS = {
    "price_monthly_sar": "REAL",
    "price_annual_sar": "REAL",
    "max_requests": "INTEGER",
    "max_users": "INTEGER",
    "max_cities": "INTEGER",
    "max_specialties": "INTEGER",
    "allowed_cities": "TEXT DEFAULT ''",
    "allowed_specialties": "TEXT DEFAULT ''",
    "features": "TEXT DEFAULT ''",
    "updated_at": "TEXT",
    # Phase 9: Moyasar plan mapping (set by admin after account setup).
    "moyasar_plan_id_monthly": "TEXT DEFAULT ''",
    "moyasar_plan_id_annual": "TEXT DEFAULT ''",
}
COMMERCIAL_PLANS = [
    ("starter", "الأساسية", "Starter", "入门版"),
    ("business", "الأعمال", "Business", "商务版"),
    ("enterprise", "المؤسسات", "Enterprise", "企业版"),
]
# Approved 2026-12-31. Annual = ten monthly payments. VAT inclusion
# is not decided, so no tax claim is encoded here.
APPROVED_PLAN_DEFAULTS = {
    "trial": {"duration_days": 7, "price_sar": 0,
              "price_monthly_sar": 0, "price_annual_sar": None,
              "max_requests": 20, "max_users": 2, "max_cities": 1,
              "max_specialties": 1,
              "features": ["dashboard", "internal_notifications"]},
    "starter": {"duration_days": 30, "price_sar": 149,
                "price_monthly_sar": 149, "price_annual_sar": 1490,
                "max_requests": 50, "max_users": 3, "max_cities": 2,
                "max_specialties": 2,
                "features": ["dashboard", "internal_notifications",
                             "invoices", "subscription_history"]},
    "business": {"duration_days": 30, "price_sar": 349,
                 "price_monthly_sar": 349, "price_annual_sar": 3490,
                 "max_requests": 200, "max_users": 10, "max_cities": 5,
                 "max_specialties": 4,
                 "features": ["dashboard", "internal_notifications",
                              "invoices", "subscription_history"]},
    "enterprise": {"duration_days": 30, "price_sar": 799,
                   "price_monthly_sar": 799, "price_annual_sar": 7990,
                   "max_requests": 1000, "max_users": 25,
                   "max_cities": None, "max_specialties": None,
                   "features": ["dashboard", "internal_notifications",
                                "invoices", "subscription_history",
                                "all_kingdom", "all_specialties"]},
}
SUBSCRIPTION_PLANS = [
    ("trial", "تجريبية", "Trial", "试用", 7),
    ("monthly", "شهرية", "Monthly", "月度", 30),
    ("annual", "سنوية", "Annual", "年度", 365),
]

COMPANY_STATUSES = ("pending", "active", "suspended", "rejected")


_READY_KEYS: set[str] = set()
_INIT_LOCK = threading.Lock()


def mark_initialized(key: str) -> None:
    if key:
        _READY_KEYS.add(key)


def _execute_script(conn, statements) -> None:
    execute_script = getattr(conn, "execute_script", None)
    if execute_script is not None:
        execute_script(statements)
    else:  # raw sqlite3 connection (unit tests)
        for statement in statements:
            conn.execute(statement)


def _insert_many(conn, table, columns, rows, conflict) -> None:
    if not rows:
        return
    placeholders = ", ".join(
        "(" + ", ".join("?" for _ in columns) + ")" for _ in rows)
    params = [value for row in rows for value in row]
    conn.execute(
        f"INSERT INTO {table} ({', '.join(columns)}) VALUES "
        f"{placeholders} ON CONFLICT ({conflict}) DO NOTHING", params)


def init_tenancy(conn, force: bool = False) -> None:
    """Create tenant tables, seed reference data, migrate leads.

    Additive only: never drops or rewrites existing data.
    Once per process/database when the connection carries a schema
    key (app.Conn): route handlers call this on nearly every
    request, and re-running ~100 DDL/seed statements against remote
    Neon each time is what timed out Preview. Raw connections
    without a key (unit tests) always run, preserving the old
    re-runnable migration semantics; ``force`` does the same.
    """
    key = getattr(conn, "_schema_key", None)
    if key and not force and key in _READY_KEYS:
        return
    with _INIT_LOCK:
        if key and not force and key in _READY_KEYS:
            return
        _init_tenancy(conn)
        if key:
            _READY_KEYS.add(key)


def _init_tenancy(conn) -> None:
    _execute_script(conn, _SCHEMA)
    tables = (("leads", _LEAD_COLUMNS),
              ("companies", _COMPANY_COLUMNS),
              ("subscription_plans", _PLAN_COLUMNS),
              ("lead_assignments", _ASSIGNMENT_COLUMNS))
    if getattr(conn, "pg", False):
        _execute_script(conn, [
            f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {ddl}"
            for table, columns in tables
            for column, ddl in columns.items()])
    else:
        for table, columns in tables:
            cols = [r[1] for r in
                    conn.execute(f"PRAGMA table_info({table})").fetchall()]
            _execute_script(conn, [
                f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"
                for column, ddl in columns.items() if column not in cols])
    _insert_many(
        conn, "specialties",
        ("slug", "name_ar", "name_en", "requires_review", "sort"),
        [(slug, name_ar, name_en, review, sort)
         for sort, (slug, name_ar, name_en, review)
         in enumerate(SPECIALTIES)], "slug")
    _insert_many(
        conn, "cities", ("slug", "name_ar", "is_nationwide", "sort"),
        [(slug, name_ar, nationwide, sort)
         for sort, (slug, name_ar, nationwide) in enumerate(CITIES)],
        "slug")
    now = _now()
    _insert_many(
        conn, "subscription_plans",
        ("code", "name_ar", "name_en", "name_zh", "duration_days",
         "sort", "created_at"),
        [(code, ar, en, zh, days, sort, now)
         for sort, (code, ar, en, zh, days)
         in enumerate(SUBSCRIPTION_PLANS)], "code")
    _insert_many(
        conn, "subscription_plans",
        ("code", "name_ar", "name_en", "name_zh", "duration_days",
         "price_sar", "is_active", "sort", "created_at"),
        [(code, ar, en, zh, 30,
          APPROVED_PLAN_DEFAULTS[code]["price_monthly_sar"], 1,
          10 + sort, now)
         for sort, (code, ar, en, zh) in enumerate(COMMERCIAL_PLANS)],
        "code")
    # Activate approved defaults on fresh plans and migrate the old
    # unapproved seed (inactive + NULL price) exactly once. If an
    # admin later deactivates or reprices a plan, its non-NULL price
    # prevents this migration from overwriting that decision.
    for code, defaults in APPROVED_PLAN_DEFAULTS.items():
        conn.execute(
            "UPDATE subscription_plans SET duration_days = ?, "
            "price_sar = ?, price_monthly_sar = ?, "
            "price_annual_sar = ?, max_requests = ?, max_users = ?, "
            "max_cities = ?, max_specialties = ?, features = ?, "
            "is_active = 1, updated_at = ? WHERE code = ? AND "
            "(price_monthly_sar IS NULL OR max_requests IS NULL)",
            (defaults["duration_days"], defaults["price_sar"],
             defaults["price_monthly_sar"],
             defaults["price_annual_sar"], defaults["max_requests"],
             defaults["max_users"], defaults["max_cities"],
             defaults["max_specialties"],
             json.dumps(defaults["features"], ensure_ascii=False),
             _now(), code))
    # Phase 9 review backfill: existing external plan ids become
    # immutable plan versions (idempotent).
    for row in conn.execute(
            "SELECT * FROM subscription_plans WHERE "
            "COALESCE(moyasar_plan_id_monthly, '') <> '' OR "
            "COALESCE(moyasar_plan_id_annual, '') <> ''").fetchall():
        _record_provider_plan_versions(
            conn, _plan_view(row), actor="migration")
    _execute_script(conn, [
        "UPDATE companies SET subscription_started_at = created_at "
        "WHERE subscription_started_at IS NULL",
        "UPDATE companies SET subscription_plan = 'trial' "
        "WHERE subscription_plan IS NULL OR subscription_plan = ''",
        # Phase 6 backfill (additive, idempotent): accepted
        # assignments from earlier phases start processing at
        # 'accepted', and every existing assignment gets its
        # in-dashboard notification once.
        "UPDATE lead_assignments SET processing_status = 'accepted' "
        "WHERE status = 'accepted' "
        "AND (processing_status IS NULL OR processing_status = '')",
        "INSERT INTO company_notifications (company_id, lead_id, kind, "
        "alert_priority, created_at) "
        "SELECT company_id, lead_id, 'new_request', "
        "COALESCE(alert_priority, 0), sent_at FROM lead_assignments "
        "WHERE true "
        "ON CONFLICT (company_id, lead_id, kind) DO NOTHING",
    ])

# --- Companies / users ----------------------------------------------

def create_company(conn, name: str, *, status: str = "pending",
                   subscription_status: str = "trial",
                   subscription_expires_at: str | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO companies (name, status, subscription_status, "
        "subscription_expires_at, created_at, subscription_started_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (name, status, subscription_status, subscription_expires_at,
         _now(), _now()))
    return cur.lastrowid


def create_user(conn, email: str, password: str, *, role: str = "company",
                company_id: int | None = None) -> int:
    if company_id:
        company = conn.execute(
            "SELECT * FROM companies WHERE id = ?",
            (company_id,)).fetchone()
        if company is not None:
            plan = _plan_row(conn, dict(company).get("subscription_plan"))
            if plan is not None and plan.get("max_users") is not None:
                row = conn.execute(
                    "SELECT COUNT(*) AS n FROM users WHERE company_id = ?",
                    (company_id,)).fetchone()
                if int(dict(row)["n"] or 0) >= int(plan["max_users"]):
                    raise ValueError("plan user limit reached")
    cur = conn.execute(
        "INSERT INTO users (company_id, email, password_hash, role, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (company_id, email.strip().lower(), hash_password(password), role, _now()))
    return cur.lastrowid


_DUMMY_HASH = None


def authenticate_user(conn, email: str, password: str) -> dict | None:
    global _DUMMY_HASH
    row = conn.execute(
        "SELECT * FROM users WHERE email = ? AND is_active = 1",
        (email.strip().lower(),)).fetchone()
    if row is None:
        # Spend the same hashing time so timing does not reveal
        # whether the account exists.
        if _DUMMY_HASH is None:
            _DUMMY_HASH = hash_password(secrets.token_hex(16))
        verify_password(password, _DUMMY_HASH)
        return None
    user = dict(row)
    if not verify_password(password, user["password_hash"]):
        return None
    return user



# --- Customers (Phase 10) -------------------------------------------
# Separate from company users: a customer can never hold a company or
# platform role, and company registration cannot create a customer.

def register_customer(conn, *, name, email, phone, password) -> int | None:
    """Create a customer account, or None for any invalid/duplicate
    input (indistinguishable, so existence is never revealed)."""
    name = (name or "").strip()
    email = (email or "").strip().lower()
    phone_norm = normalize_saudi_phone(phone or "") if (phone or "").strip() else ""
    if not (2 <= len(name) <= 120 and _EMAIL_RE.match(email)
            and phone_norm is not None and _valid_password(password or "")):
        return None
    for table in ("customers", "users"):
        if conn.execute(f"SELECT id FROM {table} WHERE email = ?",
                        (email,)).fetchone() is not None:
            return None
    cur = conn.execute(
        "INSERT INTO customers (name, email, phone, password_hash, "
        "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        (name, email, phone_norm or "", hash_password(password), _now(), _now()))
    return cur.lastrowid


def authenticate_customer(conn, email: str, password: str) -> dict | None:
    global _DUMMY_HASH
    row = conn.execute(
        "SELECT * FROM customers WHERE email = ? AND is_active = 1",
        ((email or "").strip().lower(),)).fetchone()
    if row is None:
        if _DUMMY_HASH is None:
            _DUMMY_HASH = hash_password(secrets.token_hex(16))
        verify_password(password or "", _DUMMY_HASH)
        return None
    customer = dict(row)
    if not verify_password(password or "", customer["password_hash"]):
        return None
    customer.pop("password_hash", None)
    return customer


def customer_requests(conn, customer_id: int) -> list[dict]:
    """Own requests only, with aggregate assignment progress and no
    company identities (names/ids are never exposed to customers)."""
    rows = conn.execute(
        "SELECT l.id, l.service, l.details, l.category, l.priority, "
        "l.status, l.created_at, l.city, l.request_type, "
        "l.consent_given, l.distribution_status, l.distribution_reason, "
        "(SELECT COUNT(*) FROM lead_assignments la WHERE la.lead_id = l.id) "
        "AS assigned_count, "
        "(SELECT COUNT(*) FROM lead_assignments la WHERE la.lead_id = l.id "
        "AND la.status = 'accepted') AS accepted_count, "
        "(SELECT COUNT(*) FROM lead_assignments la WHERE la.lead_id = l.id "
        "AND la.processing_status = 'completed') AS completed_count "
        "FROM leads l WHERE l.customer_id = ? ORDER BY l.id DESC",
        (customer_id,)).fetchall()
    return [dict(r) for r in rows]


def _link(conn, table: str, column: str, ref_table: str,
          company_id: int, slugs: list[str]) -> None:
    for slug in slugs:
        row = conn.execute(
            f"SELECT id FROM {ref_table} WHERE slug = ?", (slug,)).fetchone()
        if row is None:
            raise ValueError(f"unknown {ref_table} slug: {slug}")
        conn.execute(
            f"INSERT INTO {table} (company_id, {column}) VALUES (?, ?) "
            f"ON CONFLICT (company_id, {column}) DO NOTHING",
            (company_id, dict(row)["id"]))


def set_company_specialties(conn, company_id: int, slugs: list[str]) -> None:
    _link(conn, "company_specialties", "specialty_id", "specialties",
          company_id, slugs)


def set_company_cities(conn, company_id: int, slugs: list[str]) -> None:
    _link(conn, "company_cities", "city_id", "cities", company_id, slugs)


# --- Distribution ----------------------------------------------------

def _plan_row(conn, code):
    if conn is None or not code:
        return None
    row = conn.execute(
        "SELECT * FROM subscription_plans WHERE code = ?",
        (str(code),)).fetchone()
    return dict(row) if row else None


def _json_list(value) -> list:
    if isinstance(value, list):
        return [str(v) for v in value]
    try:
        parsed = json.loads(value or "[]")
    except (ValueError, TypeError):
        return []
    return [str(v) for v in parsed] if isinstance(parsed, list) else []


def subscription_usage(conn, company: dict) -> int:
    """Requests received in the current subscription window."""
    started = company.get("subscription_started_at")
    if started:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM lead_assignments "
            "WHERE company_id = ? AND sent_at >= ?",
            (company["id"], started)).fetchone()
    else:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM lead_assignments "
            "WHERE company_id = ?", (company["id"],)).fetchone()
    return int(dict(row)["n"] or 0)


def _eligible(company: dict, now: str, conn=None,
              specialty_slug: str | None = None,
              city_slug: str | None = None) -> bool:
    # Approved company + live subscription only. Expired, suspended,
    # paused and cancelled subscriptions receive no new requests;
    # assignments made earlier are never touched by this check.
    # Provider status is separate from the internal status; see
    # PROVIDER_ELIGIBILITY. past_due is not fully paid: routing
    # only during an admin-approved grace period (grace_until is
    # set only when the admin approved a grace duration).
    if company["status"] != "active":
        return False
    provider_status = str(
        company.get("provider_subscription_status") or "").lower()
    if provider_status in ("paused", "expired"):
        return False
    if company["subscription_status"] in ("suspended", "paused"):
        return False
    grace = company.get("grace_until")
    grace_live = bool(grace and str(grace) > now)
    if company["subscription_status"] == "past_due" \
            or provider_status == "past_due":
        if not grace_live:
            return False
    elif company["subscription_status"] not in ELIGIBLE_SUBSCRIPTIONS:
        return False
    expires = company.get("subscription_expires_at")
    if expires and str(expires) <= now and not grace_live:
        return False
    if conn is not None:
        plan = _plan_row(conn, company.get("subscription_plan"))
        if plan is not None:
            allowed_specs = _json_list(plan.get("allowed_specialties"))
            if (allowed_specs and specialty_slug
                    and specialty_slug not in allowed_specs):
                return False
            allowed_cities = _json_list(plan.get("allowed_cities"))
            if (allowed_cities and city_slug
                    and city_slug not in allowed_cities
                    and "all-kingdom" not in allowed_cities):
                return False
            max_requests = plan.get("max_requests")
            if (max_requests is not None
                    and subscription_usage(conn, company) >= int(max_requests)):
                return False
            # Trial companies may explore coverage; finite city/spec
            # counts bind paid active plans (request cap still binds).
            for limit_key, table, join_table, ref_column in (() if company.get("subscription_plan") == "trial" else (
                    ("max_cities", "cities", "company_cities", "city_id"),
                    ("max_specialties", "specialties",
                     "company_specialties", "specialty_id"))):
                limit = plan.get(limit_key)
                if limit is None:
                    continue
                slugs = [dict(r)["slug"] for r in conn.execute(
                    f"SELECT t.slug FROM {join_table} j JOIN {table} t "
                    f"ON t.id = j.{ref_column} WHERE j.company_id = ?",
                    (company["id"],)).fetchall()]
                # Nationwide coverage exceeds any finite city limit.
                if len(slugs) > int(limit) or (
                        limit_key == "max_cities"
                        and "all-kingdom" in slugs):
                    return False
    return True


def _parse_ts(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def lead_is_urgent(lead: dict) -> bool:
    """Urgent = High priority or Critical/High AI urgency level."""
    if (lead.get("priority") or "") == "High":
        return True
    raw = lead.get("ai_analysis")
    try:
        analysis = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except (ValueError, TypeError):
        analysis = {}
    level = ((analysis.get("urgency") or {}).get("level")
             or analysis.get("urgency_level") or "")
    return level in ("Critical", "High")


def log_assignment_event(conn, lead_id: int, company_id: int,
                         event_type: str, *, from_status: str = "",
                         to_status: str = "", note: str = "",
                         now: str | None = None) -> None:
    """Timestamped audit row for every assignment status change."""
    conn.execute(
        "INSERT INTO assignment_events (lead_id, company_id, event_type, "
        "from_status, to_status, note, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (lead_id, company_id, event_type, from_status, to_status,
         (note or "")[:500], now or _now()))


def _notify_new_request(conn, lead_id: int, company_id: int, now: str,
                        urgent: bool) -> None:
    # Arrival notification only -- it is NOT acceptance. The company
    # must still take the explicit accept/reject action.
    conn.execute(
        "INSERT INTO company_notifications (company_id, lead_id, kind, "
        "alert_priority, created_at) VALUES (?, ?, 'new_request', ?, ?) "
        "ON CONFLICT (company_id, lead_id, kind) DO NOTHING",
        (company_id, lead_id, 1 if urgent else 0, now))


def _assign(conn, lead_id: int, company_id: int, now: str,
            urgent: bool = False) -> bool:
    cur = conn.execute(
        "INSERT INTO lead_assignments (lead_id, company_id, status, sent_at, "
        "alert_priority) VALUES (?, ?, 'sent', ?, ?) "
        "ON CONFLICT (lead_id, company_id) DO NOTHING",
        (lead_id, company_id, now, 1 if urgent else 0))
    if cur.rowcount:
        _notify_new_request(conn, lead_id, company_id, now, urgent)
        log_assignment_event(conn, lead_id, company_id, "assigned",
                             to_status="sent", now=now)
    return bool(cur.rowcount)


def _response_stats(conn, company_id: int, now_dt: datetime) -> dict:
    """Past response speed + recent load for fair ranking."""
    rows = conn.execute(
        "SELECT sent_at, responded_at FROM lead_assignments "
        "WHERE company_id = ?", (company_id,)).fetchall()
    durations, recent = [], 0
    cutoff = now_dt - timedelta(days=30)
    for row in rows:
        row = dict(row)
        sent = _parse_ts(row.get("sent_at"))
        if sent and sent >= cutoff:
            recent += 1
        responded = _parse_ts(row.get("responded_at"))
        if sent and responded and responded >= sent:
            durations.append((responded - sent).total_seconds())
    return {"avg_response": (sum(durations) / len(durations)
                             if durations else None),
            "recent_count": recent, "total_count": len(rows)}


def resolve_customer_city(conn, value: str):
    """Approved customer city (slug or Arabic name); nationwide is a
    company coverage option, never a customer city."""
    value = (value or "").strip()
    if not value:
        return None
    row = conn.execute(
        "SELECT * FROM cities WHERE (slug = ? OR name_ar = ?) "
        "AND is_nationwide = 0 AND is_active = 1", (value, value)).fetchone()
    return dict(row) if row else None


def _distribute_lead(conn, lead_id: int, *, now: str | None = None,
                    reviewed_specialty: str | None = None) -> dict:
    """Smart distribution (Phase 5). Specialty + city match first
    (nationwide covers any city, specialty always required); only
    active, approved companies with a live subscription; at most
    three; ranked by match accuracy, past response speed, then fair
    rotation. A new company with no history gets the median response
    time of its peers, never last place by default. Consent,
    consultation privacy, targeted-complaint and "other" manual
    review rules are enforced before any assignment.
    reviewed_specialty is the platform admin's manual-review choice
    for an "other" request; all other rules still apply."""
    now = now or _now()
    now_dt = _parse_ts(now) or datetime.now(timezone.utc)
    row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if row is None:
        return {"assigned": [], "reason": "lead_not_found"}
    lead = dict(row)
    urgent = lead_is_urgent(lead)
    if (lead.get("request_type") or "service") == "consultation":
        return {"assigned": [], "reason": "consultation_not_distributed",
                "urgent": urgent}
    if not lead.get("consent_given"):
        return {"assigned": [], "reason": "no_consent", "urgent": urgent}

    # A complaint aimed at a specific company goes only there,
    # never to a competitor as a sales opportunity.
    if (lead.get("request_type") == "complaint"
            and lead.get("target_company_id")):
        target = conn.execute(
            "SELECT * FROM companies WHERE id = ?",
            (lead["target_company_id"],)).fetchone()
        if target is None or not _eligible(
                dict(target), now, conn,
                CATEGORY_TO_SPECIALTY.get(lead.get("category") or "", "other"),
                (lead.get("city") or "").strip()):
            return {"assigned": [], "reason": "target_company_ineligible",
                    "urgent": urgent}
        already = assignment_for(conn, lead_id,
                                 lead["target_company_id"]) is not None
        assigned = [lead["target_company_id"]] if _assign(
            conn, lead_id, lead["target_company_id"], now, urgent) else []
        return {"assigned": assigned,
                "reason": "already_distributed" if already and not assigned
                else "targeted_complaint",
                "urgent": urgent}

    if reviewed_specialty:
        reviewed = conn.execute(
            "SELECT * FROM specialties WHERE slug = ? AND is_active = 1",
            (reviewed_specialty.strip(),)).fetchone()
        if reviewed is None or dict(reviewed)["requires_review"]:
            return {"assigned": [], "reason": "unknown_specialty",
                    "urgent": urgent}
        conn.execute(
            "UPDATE leads SET distribution_specialty = ? WHERE id = ?",
            (reviewed_specialty.strip(), lead_id))
        lead["distribution_specialty"] = reviewed_specialty.strip()

    slug = (lead.get("distribution_specialty")
            or CATEGORY_TO_SPECIALTY.get(lead.get("category") or "", "other"))
    specialty = conn.execute(
        "SELECT * FROM specialties WHERE slug = ? AND is_active = 1",
        (slug,)).fetchone()
    if specialty is None:
        return {"assigned": [], "reason": "unknown_specialty", "urgent": urgent}
    specialty = dict(specialty)
    if specialty["requires_review"]:
        return {"assigned": [], "reason": "requires_review", "urgent": urgent}

    city_value = (lead.get("city") or "").strip()
    city = conn.execute(
        "SELECT * FROM cities WHERE (slug = ? OR name_ar = ?) AND is_active = 1 "
        "AND is_nationwide = 0",
        (city_value, city_value)).fetchone()
    if city is None:
        return {"assigned": [], "reason": "unknown_city", "urgent": urgent}
    city = dict(city)

    rows = conn.execute(
        "SELECT c.*, "
        "EXISTS (SELECT 1 FROM company_cities cc WHERE cc.company_id = c.id "
        "        AND cc.city_id = ?) AS exact_city "
        "FROM companies c "
        "JOIN company_specialties cs ON cs.company_id = c.id "
        "  AND cs.specialty_id = ? "
        "WHERE EXISTS (SELECT 1 FROM company_cities cc "
        "              JOIN cities ci ON ci.id = cc.city_id "
        "              WHERE cc.company_id = c.id AND ci.is_active = 1 "
        "                AND (cc.city_id = ? OR ci.is_nationwide = 1))",
        (city["id"], specialty["id"], city["id"])).fetchall()
    candidates = [dict(r) for r in rows
                  if _eligible(dict(r), now, conn, slug, city["slug"])]
    for company in candidates:
        company.update(_response_stats(conn, company["id"], now_dt))
    # Neutral speed for a new company is the median of its own match
    # tier (exact-city peers for exact-city, nationwide for nationwide).
    for exact in (True, False):
        known = [c["avg_response"] for c in candidates
                 if bool(c["exact_city"]) is exact
                 and c["avg_response"] is not None]
        neutral = statistics.median(known) if known else 0.0
        for company in candidates:
            if (bool(company["exact_city"]) is exact
                    and company["avg_response"] is None):
                company["avg_response"] = neutral
    # Match accuracy, then response speed, then fair rotation by
    # recent (30-day) load, then total load, then id for stability.
    candidates.sort(key=lambda c: (0 if c["exact_city"] else 1,
                                   c["avg_response"], c["recent_count"],
                                   c["total_count"], c["id"]))
    existing = conn.execute(
        "SELECT COUNT(*) AS n FROM lead_assignments WHERE lead_id = ?",
        (lead_id,)).fetchone()
    slots = max(0, MAX_ASSIGNMENTS - int(dict(existing)["n"]))
    assigned = []
    for company in candidates:
        if len(assigned) >= slots:
            break
        # Already-assigned companies are skipped without wasting a
        # slot; the unique constraint makes duplicates impossible.
        if _assign(conn, lead_id, company["id"], now, urgent):
            assigned.append(company["id"])
    if assigned:
        reason = "distributed"
    elif int(dict(existing)["n"]) > 0:
        reason = "already_distributed"
    else:
        # No suitable company: the lead stays saved, undistributed,
        # with this explicit reason recorded on the lead itself.
        reason = "no_matching_company"
    return {"assigned": assigned, "urgent": urgent, "reason": reason}


DISTRIBUTION_STATUS_BY_REASON = {
    "distributed": "distributed",
    "targeted_complaint": "distributed",
    "already_distributed": "distributed",
    "no_matching_company": "saved_no_matching_company",
    "requires_review": "pending_manual_review",
    "target_company_ineligible": "pending_manual_review",
    "unknown_specialty": "pending_manual_review",
    "unknown_city": "pending_manual_review",
    "no_consent": "not_shared_no_consent",
    "consultation_not_distributed": "private_consultation",
}


def distribute_lead(conn, lead_id: int, *, now: str | None = None,
                    reviewed_specialty: str | None = None) -> dict:
    """Distribute and persist the outcome (status + reason) on the
    lead, so every surface reports the same clear state."""
    result = _distribute_lead(conn, lead_id, now=now,
                              reviewed_specialty=reviewed_specialty)
    result["status"] = DISTRIBUTION_STATUS_BY_REASON.get(
        result.get("reason", ""), "saved_undistributed")
    if result.get("reason") != "lead_not_found":
        conn.execute(
            "UPDATE leads SET distribution_status = ?, "
            "distribution_reason = ? WHERE id = ?",
            (result["status"], result.get("reason", ""), lead_id))
        # Persist now; also releases the write lock for other
        # connections instead of holding it to the caller's exit.
        commit = getattr(conn, "commit", None)
        if callable(commit):
            commit()
    return result


def redistribute_lead(conn, lead_id: int, *,
                      reviewed_specialty: str | None = None,
                      now: str | None = None) -> dict:
    """Platform-admin manual (re)distribution after review. Fills the
    remaining slots under exactly the same rules as automatic
    distribution; never duplicates or exceeds three companies."""
    return distribute_lead(conn, lead_id, now=now,
                           reviewed_specialty=reviewed_specialty)


def assignment_for(conn, lead_id: int, company_id: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM lead_assignments WHERE lead_id = ? AND company_id = ?",
        (lead_id, company_id)).fetchone()
    return dict(row) if row else None


def mark_assignment_received(conn, lead_id: int, company_id: int, *,
                             now: str | None = None) -> bool:
    """Record first opening by the assigned company (received_at).
    Only that company's own assignment can be marked. Receipt is
    NOT acceptance: status stays 'sent' until the company takes the
    explicit accept/reject action in respond_assignment."""
    assignment = assignment_for(conn, lead_id, company_id)
    if assignment is None:
        return False
    stamp = now or _now()
    cur = conn.execute(
        "UPDATE lead_assignments SET received_at = ? "
        "WHERE lead_id = ? AND company_id = ? AND received_at IS NULL",
        (stamp, lead_id, company_id))
    if cur.rowcount:
        # Receipt is logged but is NOT acceptance: status unchanged.
        log_assignment_event(conn, lead_id, company_id, "received",
                             from_status=assignment["status"],
                             to_status=assignment["status"], now=stamp)
    return True


def respond_assignment(conn, lead_id: int, company_id: int, *,
                       accept: bool, reason: str = "",
                       now: str | None = None) -> bool:
    """Record a company's explicit accept/reject with its timestamp.
    Only a still-'sent' assignment can transition (once, guarded);
    receipt/notification alone never changes status. Rejection
    requires a reason, stored on the assignment and in the event log."""
    reason = (reason or "").strip()
    if not accept and not reason:
        return False
    before = assignment_for(conn, lead_id, company_id)
    stamp = now or _now()
    cur = conn.execute(
        "UPDATE lead_assignments SET status = ?, responded_at = ?, "
        "received_at = COALESCE(received_at, ?), "
        "processing_status = ?, processing_updated_at = ?, "
        "rejection_reason = ? "
        "WHERE lead_id = ? AND company_id = ? AND status = 'sent'",
        ("accepted" if accept else "rejected", stamp, stamp,
         "accepted" if accept else "", stamp,
         "" if accept else reason[:500], lead_id, company_id))
    if cur.rowcount:
        if before is not None and not before.get("received_at"):
            log_assignment_event(conn, lead_id, company_id, "received",
                                 from_status="sent", to_status="sent",
                                 now=stamp)
        log_assignment_event(
            conn, lead_id, company_id,
            "accepted" if accept else "rejected",
            from_status="sent",
            to_status="accepted" if accept else "rejected",
            note="" if accept else reason, now=stamp)
    return bool(cur.rowcount)


def update_processing_status(conn, lead_id: int, company_id: int,
                             new_status: str, *,
                             now: str | None = None) -> bool:
    """Advance processing after acceptance, logical sequence only.
    Every change is timestamped on the assignment and event log."""
    assignment = assignment_for(conn, lead_id, company_id)
    if assignment is None or assignment["status"] != "accepted":
        return False
    current = assignment.get("processing_status") or "accepted"
    if new_status not in PROCESSING_TRANSITIONS.get(current, ()):
        return False
    stamp = now or _now()
    cur = conn.execute(
        "UPDATE lead_assignments SET processing_status = ?, "
        "processing_updated_at = ? WHERE lead_id = ? AND company_id = ? "
        "AND status = 'accepted' AND processing_status = ?",
        (new_status, stamp, lead_id, company_id, current))
    if cur.rowcount:
        log_assignment_event(conn, lead_id, company_id, "processing",
                             from_status=current, to_status=new_status,
                             now=stamp)
    return bool(cur.rowcount)


def assignment_events(conn, lead_id: int, company_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM assignment_events WHERE lead_id = ? "
        "AND company_id = ? ORDER BY id ASC", (lead_id, company_id)).fetchall()
    return [dict(r) for r in rows]


def company_stats(conn, company_id: int) -> dict:
    """Real counts from this company's assignments only."""
    row = conn.execute(
        "SELECT COUNT(*) AS total, "
        "SUM(CASE WHEN status = 'sent' THEN 1 ELSE 0 END) AS new_count, "
        "SUM(CASE WHEN status = 'accepted' THEN 1 ELSE 0 END) AS accepted, "
        "SUM(CASE WHEN status = 'rejected' THEN 1 ELSE 0 END) AS rejected, "
        "SUM(CASE WHEN processing_status = 'in_progress' THEN 1 ELSE 0 END) "
        "AS in_progress, "
        "SUM(CASE WHEN processing_status = 'completed' THEN 1 ELSE 0 END) "
        "AS completed "
        "FROM lead_assignments WHERE company_id = ?",
        (company_id,)).fetchone()
    stats = {k: int(v or 0) for k, v in dict(row).items()}
    stats["new"] = stats.pop("new_count")
    return stats


def company_notifications(conn, company_id: int) -> list[dict]:
    """Own notifications, urgent first then newest."""
    rows = conn.execute(
        "SELECT n.*, l.request_type, l.category, l.city, l.priority, "
        "l.service FROM company_notifications n "
        "JOIN leads l ON l.id = n.lead_id WHERE n.company_id = ? "
        "ORDER BY n.is_read ASC, n.alert_priority DESC, n.id DESC",
        (company_id,)).fetchall()
    return [dict(r) for r in rows]


def mark_notification_read(conn, company_id: int,
                           notification_id: int, *,
                           now: str | None = None) -> bool:
    cur = conn.execute(
        "UPDATE company_notifications SET is_read = 1, "
        "read_at = COALESCE(read_at, ?) "
        "WHERE id = ? AND company_id = ?",
        (now or _now(), notification_id, company_id))
    return bool(cur.rowcount)


def mark_all_notifications_read(conn, company_id: int, *,
                                now: str | None = None) -> int:
    cur = conn.execute(
        "UPDATE company_notifications SET is_read = 1, "
        "read_at = COALESCE(read_at, ?) "
        "WHERE company_id = ? AND is_read = 0",
        (now or _now(), company_id))
    return int(cur.rowcount or 0)


# --- Company registration / profile (Phase 3) ------------------------

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")


def normalize_saudi_phone(value: str) -> str | None:
    """Return +9665xxxxxxxx or None for a non-Saudi-mobile number."""
    digits = re.sub(r"[\s\-()]+", "", (value or "").strip())
    if digits.startswith("+966"):
        digits = digits[4:]
    elif digits.startswith("966"):
        digits = digits[3:]
    elif digits.startswith("0"):
        digits = digits[1:]
    if re.fullmatch(r"5\d{8}", digits):
        return "+966" + digits
    return None


def _valid_password(password: str) -> bool:
    return (len(password or "") >= 10
            and any(c.isalpha() for c in password)
            and any(c.isdigit() for c in password))


def _valid_slugs(conn, table: str, slugs) -> list[str] | None:
    cleaned = []
    for slug in slugs or []:
        slug = str(slug).strip()
        if slug and slug not in cleaned:
            cleaned.append(slug)
    if not cleaned:
        return None
    for slug in cleaned:
        row = conn.execute(
            f"SELECT id FROM {table} WHERE slug = ? AND is_active = 1",
            (slug,)).fetchone()
        if row is None:
            return None
    return cleaned


def validate_company_data(conn, *, name, email, phone, bio, password=None,
                          specialties, cities) -> dict | None:
    """Normalized data or None. One generic failure for every cause,
    including a duplicate email, so responses never reveal whether
    an account already exists."""
    name = (name or "").strip()
    email = (email or "").strip().lower()
    bio = (bio or "").strip()
    phone_norm = normalize_saudi_phone(phone or "")
    specs = _valid_slugs(conn, "specialties", specialties)
    city_slugs = _valid_slugs(conn, "cities", cities)
    if not (2 <= len(name) <= 120 and _EMAIL_RE.match(email)
            and phone_norm and len(bio) <= 1000
            and specs and city_slugs):
        return None
    if password is not None and not _valid_password(password):
        return None
    return {"name": name, "email": email, "phone": phone_norm,
            "bio": bio, "specialties": specs, "cities": city_slugs}


def _replace_links(conn, table, column, ref_table, company_id, slugs):
    conn.execute(f"DELETE FROM {table} WHERE company_id = ?", (company_id,))
    _link(conn, table, column, ref_table, company_id, slugs)


def register_company(conn, *, name, email, phone, bio, password,
                     specialties, cities) -> int | None:
    """Create a pending company + its independent admin account.

    Returns the company id, or None for any invalid/duplicate input
    (indistinguishable to the caller). Status starts 'pending'
    (قيد المراجعة); only the platform admin can approve it, and the
    distribution rules already exclude non-active companies.
    """
    data = validate_company_data(
        conn, name=name, email=email, phone=phone, bio=bio,
        password=password, specialties=specialties, cities=cities)
    if data is None:
        return None
    taken = conn.execute(
        "SELECT id FROM users WHERE email = ?", (data["email"],)).fetchone()
    if taken is not None:
        return None
    taken = conn.execute(
        "SELECT id FROM companies WHERE lower(email) = ?",
        (data["email"],)).fetchone()
    if taken is not None:
        return None
    company_id = create_company(conn, data["name"], status="pending")
    conn.execute(
        "UPDATE companies SET email = ?, phone = ?, bio = ?, "
        "updated_at = ? WHERE id = ?",
        (data["email"], data["phone"], data["bio"], _now(), company_id))
    create_user(conn, data["email"], password,
                role="company_admin", company_id=company_id)
    _replace_links(conn, "company_specialties", "specialty_id",
                   "specialties", company_id, data["specialties"])
    _replace_links(conn, "company_cities", "city_id",
                   "cities", company_id, data["cities"])
    return company_id


def company_profile(conn, company_id: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
    if row is None:
        return None
    profile = dict(row)
    profile["specialties"] = [dict(r)["slug"] for r in conn.execute(
        "SELECT s.slug FROM company_specialties cs "
        "JOIN specialties s ON s.id = cs.specialty_id "
        "WHERE cs.company_id = ? ORDER BY s.sort", (company_id,)).fetchall()]
    profile["cities"] = [dict(r)["slug"] for r in conn.execute(
        "SELECT c.slug FROM company_cities cc "
        "JOIN cities c ON c.id = cc.city_id "
        "WHERE cc.company_id = ? ORDER BY c.sort", (company_id,)).fetchall()]
    return profile


def update_company_profile(conn, company_id: int, *, name, email, phone,
                           bio, specialties, cities) -> bool:
    """Edit own profile only. Status, subscription and approval are
    never touched here, whatever extra fields the client sent."""
    data = validate_company_data(
        conn, name=name, email=email, phone=phone, bio=bio,
        specialties=specialties, cities=cities)
    if data is None:
        return False
    current = company_profile(conn, company_id)
    plan = _plan_row(conn, (current or {}).get("subscription_plan"))
    if plan and (current or {}).get("subscription_plan") != "trial":
        if (plan.get("max_cities") is not None and (
                len(data["cities"]) > int(plan["max_cities"])
                or "all-kingdom" in data["cities"])):
            return False
        if (plan.get("max_specialties") is not None
                and len(data["specialties"])
                > int(plan["max_specialties"])):
            return False
    # Email must stay unique across other companies/users.
    clash = conn.execute(
        "SELECT id FROM users WHERE email = ? "
        "AND (company_id IS NULL OR company_id != ?)",
        (data["email"], company_id)).fetchone()
    if clash is not None:
        return False
    clash = conn.execute(
        "SELECT id FROM companies WHERE lower(email) = ? AND id != ?",
        (data["email"], company_id)).fetchone()
    if clash is not None:
        return False
    cur = conn.execute(
        "UPDATE companies SET name = ?, email = ?, phone = ?, bio = ?, "
        "updated_at = ? WHERE id = ?",
        (data["name"], data["email"], data["phone"], data["bio"],
         _now(), company_id))
    if not cur.rowcount:
        return False
    conn.execute(
        "UPDATE users SET email = ? WHERE company_id = ? "
        "AND role = 'company_admin'",
        (data["email"], company_id))
    _replace_links(conn, "company_specialties", "specialty_id",
                   "specialties", company_id, data["specialties"])
    _replace_links(conn, "company_cities", "city_id",
                   "cities", company_id, data["cities"])
    return True


def list_companies(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM companies ORDER BY id DESC").fetchall()
    return [company_profile(conn, dict(r)["id"]) for r in rows]


def set_company_status(conn, company_id: int, status: str, *,
                       actor: str = "platform_admin") -> bool:
    """Platform-admin approval/activation. Approving sets 'active'
    (eligible for distribution); anything else blocks distribution."""
    if status not in COMPANY_STATUSES:
        return False
    approved_at = _now() if status == "active" else None
    if status == "active":
        cur = conn.execute(
            "UPDATE companies SET status = ?, approved_at = ?, "
            "updated_at = ? WHERE id = ?",
            (status, approved_at, _now(), company_id))
    else:
        cur = conn.execute(
            "UPDATE companies SET status = ?, updated_at = ? WHERE id = ?",
            (status, _now(), company_id))
    if cur.rowcount:
        log_admin_action(conn, "company_status", "company", company_id,
                         {"status": status}, actor=actor)
    return bool(cur.rowcount)


# --- Platform admin (Phase 7) ---------------------------------------
# Real data only, read from the same tables companies/customers use.
# Portable SQLite/Postgres through the app Conn wrapper; no local
# device dependency. No payment/gateway here (Phase 8+).

def log_admin_action(conn, action: str, entity_type: str = "",
                     entity_id: int | None = None, details=None, *,
                     actor: str = "platform_admin",
                     now: str | None = None) -> None:
    """Timestamped audit row for an important admin operation."""
    if isinstance(details, (dict, list)):
        details = json.dumps(details, ensure_ascii=False)
    conn.execute(
        "INSERT INTO admin_audit_log (actor, action, entity_type, "
        "entity_id, details, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (actor or "platform_admin", action, entity_type, entity_id,
         str(details or "")[:1000], now or _now()))


def admin_audit_log(conn, limit: int = 200) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM admin_audit_log ORDER BY id DESC LIMIT ?",
        (max(1, min(int(limit or 200), 1000)),)).fetchall()
    out = []
    for row in rows:
        entry = dict(row)
        try:
            entry["details_parsed"] = json.loads(entry.get("details") or "")
        except (ValueError, TypeError):
            entry["details_parsed"] = None
        out.append(entry)
    return out


def subscription_state(company: dict, now: str | None = None) -> str:
    """expired / expiring_soon (<=30 days) / active / trial / other."""
    now_dt = _parse_ts(now or _now()) or datetime.now(timezone.utc)
    expires = _parse_ts(company.get("subscription_expires_at"))
    status = company.get("subscription_status") or ""
    if status == "past_due":
        return "past_due"
    if status in ("expired", "cancelled"):
        return "expired"
    if status in ("suspended", "paused"):
        return status
    if expires is not None and expires <= now_dt:
        return "expired"
    if company.get("cancel_at_period_end"):
        return "canceled_at_period_end"
    if expires is not None and expires <= now_dt + timedelta(days=30):
        return "expiring_soon"
    return status or "none"


def _company_admin_view(conn, profile: dict, now: str | None = None) -> dict:
    profile = dict(profile)
    profile["subscription_state"] = subscription_state(profile, now)
    row = conn.execute(
        "SELECT COUNT(*) AS assigned, "
        "SUM(CASE WHEN status='accepted' THEN 1 ELSE 0 END) AS accepted, "
        "SUM(CASE WHEN status='rejected' THEN 1 ELSE 0 END) AS rejected, "
        "SUM(CASE WHEN processing_status='completed' THEN 1 ELSE 0 END) "
        "AS completed, "
        "SUM(CASE WHEN processing_status='in_progress' THEN 1 ELSE 0 END) "
        "AS in_progress "
        "FROM lead_assignments WHERE company_id = ?",
        (profile["id"],)).fetchone()
    profile["assignment_stats"] = {k: int(v or 0)
                                   for k, v in dict(row).items()}
    return profile


def admin_companies(conn, status: str | None = None,
                    now: str | None = None) -> list[dict]:
    """All registered companies, optionally classified by status:
    pending (قيد المراجعة) / active / rejected / suspended."""
    companies = list_companies(conn)
    if status:
        companies = [c for c in companies if c.get("status") == status]
    return [_company_admin_view(conn, c, now) for c in companies]


def admin_company_detail(conn, company_id: int,
                         now: str | None = None) -> dict | None:
    profile = company_profile(conn, company_id)
    return _company_admin_view(conn, profile, now) if profile else None


def _plan_view(row) -> dict:
    plan = dict(row)
    plan["allowed_cities"] = _json_list(plan.get("allowed_cities"))
    plan["allowed_specialties"] = _json_list(
        plan.get("allowed_specialties"))
    plan["features"] = _json_list(plan.get("features"))
    plan["is_active"] = bool(plan.get("is_active"))
    return plan


def list_subscription_plans(conn, include_inactive: bool = True) -> list[dict]:
    query = "SELECT * FROM subscription_plans "
    if not include_inactive:
        query += "WHERE is_active = 1 "
    rows = conn.execute(query + "ORDER BY sort ASC, id ASC").fetchall()
    return [_plan_view(r) for r in rows]


def get_subscription_plan(conn, code: str) -> dict | None:
    plan = _plan_row(conn, (code or "").strip())
    return _plan_view(plan) if plan else None



def admin_subscriptions(conn, now: str | None = None, *,
                        status: str | None = None,
                        plan: str | None = None) -> dict:
    companies = admin_companies(conn, now=now)
    rows = [{
        "id": c["id"], "name": c["name"], "status": c["status"],
        "email": c.get("email", ""), "phone": c.get("phone", ""),
        "subscription_plan": c.get("subscription_plan") or "trial",
        "subscription_status": c.get("subscription_status"),
        "subscription_state": c["subscription_state"],
        "subscription_started_at": c.get("subscription_started_at"),
        "subscription_expires_at": c.get("subscription_expires_at"),
        "requests_used": subscription_usage(conn, c),
    } for c in companies]
    if status:
        rows = [r for r in rows if status in (
            r["subscription_status"], r["subscription_state"])]
    if plan:
        rows = [r for r in rows if r["subscription_plan"] == plan]
    return {
        "plans": list_subscription_plans(conn),
        "companies": rows,
        "expired": [c["id"] for c in companies
                    if c["subscription_state"] == "expired"],
        "expiring_soon": [c["id"] for c in companies
                          if c["subscription_state"] == "expiring_soon"],
        "invoices": list_invoices(conn),
        "revenue_recorded": recorded_revenue(conn),
        "revenue_note": "manual_admin_records_not_electronic_collection",
    }


def _record_subscription(conn, company_id, *, plan, status, action,
                         started_at, expires_at, reason, actor):
    conn.execute(
        "INSERT INTO company_subscriptions (company_id, plan_code, "
        "status, action, started_at, expires_at, reason, actor, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (company_id, plan or "", status or "", action or "update",
         started_at, expires_at, (reason or "")[:500],
         actor or "platform_admin", _now()))


def subscription_history(conn, company_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM company_subscriptions WHERE company_id = ? "
        "ORDER BY id DESC", (company_id,)).fetchall()
    return [dict(r) for r in rows]


def manage_company_subscription(conn, company_id: int, *,
                                action: str = "update", plan=None,
                                status=None, started_at=None,
                                expires_at=None, reason: str = "",
                                actor: str = "platform_admin",
                                now: str | None = None) -> bool:
    """Manual subscription operations (Phase 8). No payment/gateway.

    Actions: activate, renew, suspend, pause, expire, change_plan,
    trial, update. A live (trial/active) subscription can only be
    granted to an approved company on an active plan, so routing
    eligibility can never be bypassed from the client side. Every
    operation is written to company_subscriptions and the admin
    audit log with its actor, reason and timestamp.
    """
    profile = company_profile(conn, company_id)
    if profile is None:
        return False
    action = (action or "update").strip()
    if action not in ("activate", "renew", "suspend", "pause",
                      "expire", "change_plan", "trial", "update"):
        return False
    now = now or _now()
    plan_code = (str(plan).strip() if plan is not None
                 else profile.get("subscription_plan") or "trial")
    plan_row = _plan_row(conn, plan_code)
    if plan_row is None:
        return False
    new_status = (str(status).strip() if status is not None
                  else profile.get("subscription_status") or "trial")
    if action == "activate":
        new_status = "active"
    elif action == "trial":
        new_status = "trial"
    elif action == "suspend":
        new_status = "suspended"
    elif action == "pause":
        new_status = "paused"
    elif action == "expire":
        new_status = "expired"
    elif action == "renew" and new_status not in ELIGIBLE_SUBSCRIPTIONS:
        new_status = "active"
    if new_status not in SUBSCRIPTION_STATUSES:
        return False
    if new_status in ELIGIBLE_SUBSCRIPTIONS:
        # Never activate an unapproved company or an inactive plan.
        if profile.get("status") != "active":
            return False
        if not plan_row.get("is_active"):
            return False
    new_started = started_at
    if new_started is None:
        new_started = (now if action in ("activate", "trial", "renew",
                                         "change_plan")
                       else profile.get("subscription_started_at"))
    new_expires = expires_at
    if new_expires is None and action in ("activate", "trial", "renew",
                                          "change_plan"):
        days = plan_row.get("duration_days")
        if days:
            base = _parse_ts(now) or datetime.now(timezone.utc)
            if action == "renew":
                current = _parse_ts(profile.get("subscription_expires_at"))
                if current and current > base:
                    base = current
            new_expires = (base + timedelta(days=int(days))).isoformat(
                timespec="seconds")
        else:
            new_expires = profile.get("subscription_expires_at")
    elif new_expires is None:
        new_expires = profile.get("subscription_expires_at")
    for value in (new_started, new_expires):
        if value is not None and str(value).strip() \
                and _parse_ts(value) is None:
            return False
    cur = conn.execute(
        "UPDATE companies SET subscription_plan = ?, "
        "subscription_status = ?, subscription_started_at = ?, "
        "subscription_expires_at = ?, updated_at = ? WHERE id = ?",
        (plan_code, new_status, new_started or None,
         new_expires or None, _now(), company_id))
    if not cur.rowcount:
        return False
    _record_subscription(
        conn, company_id, plan=plan_code, status=new_status,
        action=action, started_at=new_started, expires_at=new_expires,
        reason=reason, actor=actor)
    log_admin_action(conn, "company_subscription", "company", company_id,
                     {"action": action, "plan": plan_code,
                      "status": new_status, "started_at": new_started,
                      "expires_at": new_expires, "reason": reason},
                     actor=actor)
    return True


def update_company_subscription(conn, company_id: int, *, plan=None,
                                status=None, started_at=None,
                                expires_at=None, reason: str = "",
                                actor: str = "platform_admin") -> bool:
    """Backward-compatible wrapper over manage_company_subscription."""
    return manage_company_subscription(
        conn, company_id, action="update", plan=plan, status=status,
        started_at=started_at, expires_at=expires_at, reason=reason,
        actor=actor)


# --- Plans / invoices / company subscription view (Phase 8) ---------

def _clean_number(value, *, integer=False):
    if value is None or value == "":
        return None
    try:
        number = int(value) if integer else float(value)
    except (TypeError, ValueError):
        return False
    return number if number >= 0 else False


def _validate_plan_fields(conn, fields: dict) -> dict | None:
    out = {}
    for key in ("price_monthly_sar", "price_annual_sar"):
        if key in fields:
            value = _clean_number(fields[key])
            if value is False:
                return None
            out[key] = value
    if "price_sar" in fields:  # legacy single-price column
        value = _clean_number(fields["price_sar"])
        if value is False:
            return None
        out["price_sar"] = value
    for key in ("max_requests", "max_users", "max_cities",
                "max_specialties", "duration_days"):
        if key in fields:
            value = _clean_number(fields[key], integer=True)
            if value is False or value == 0:
                return None
            out[key] = value
    for key, table in (("allowed_cities", "cities"),
                       ("allowed_specialties", "specialties")):
        if key in fields:
            values = fields[key] or []
            if isinstance(values, str):
                values = [v.strip() for v in values.split(",") if v.strip()]
            cleaned = []
            for slug in values:
                slug = str(slug).strip()
                row = conn.execute(
                    f"SELECT id FROM {table} WHERE slug = ? "
                    "AND is_active = 1", (slug,)).fetchone()
                if row is None:
                    return None
                if slug not in cleaned:
                    cleaned.append(slug)
            out[key] = json.dumps(cleaned, ensure_ascii=False)
    if "features" in fields:
        values = fields["features"] or []
        if isinstance(values, str):
            values = [v.strip() for v in values.split(",") if v.strip()]
        out["features"] = json.dumps(
            [str(v)[:200] for v in values][:50], ensure_ascii=False)
    for key in ("moyasar_plan_id_monthly", "moyasar_plan_id_annual"):
        if key in fields:
            out[key] = str(fields[key] or "").strip()[:200]
    for key in ("name_ar", "name_en", "name_zh"):
        if key in fields:
            out[key] = str(fields[key] or "").strip()[:120]
    if "is_active" in fields:
        out["is_active"] = 1 if fields["is_active"] else 0
    return out


def _record_provider_plan_versions(conn, plan: dict, *,
                                   actor: str) -> None:
    """Record external plan ids as immutable price/period versions.

    A new provider plan id retires the previous current version for
    that period; old versions (and subscriptions on them) stay.
    """
    for period, key, price_key, days in (
            ("monthly", "moyasar_plan_id_monthly",
             "price_monthly_sar", 30),
            ("annual", "moyasar_plan_id_annual",
             "price_annual_sar", 365)):
        provider_plan_id = str(plan.get(key) or "").strip()
        if not provider_plan_id:
            continue
        existing = conn.execute(
            "SELECT id, is_current FROM provider_plan_versions "
            "WHERE plan_code = ? AND billing_period = ? "
            "AND provider_plan_id = ?",
            (plan["code"], period, provider_plan_id)).fetchone()
        if existing is not None:
            if not dict(existing)["is_current"]:
                conn.execute(
                    "UPDATE provider_plan_versions SET is_current = 0, "
                    "retired_at = ? WHERE plan_code = ? "
                    "AND billing_period = ? AND is_current = 1",
                    (_now(), plan["code"], period))
                conn.execute(
                    "UPDATE provider_plan_versions SET is_current = 1, "
                    "retired_at = NULL WHERE id = ?",
                    (dict(existing)["id"],))
            continue
        conn.execute(
            "UPDATE provider_plan_versions SET is_current = 0, "
            "retired_at = ? WHERE plan_code = ? AND billing_period = ? "
            "AND is_current = 1", (_now(), plan["code"], period))
        price = plan.get(price_key)
        conn.execute(
            "INSERT INTO provider_plan_versions (plan_code, "
            "billing_period, provider_plan_id, price_halalas, "
            "duration_days, is_current, created_by, created_at) "
            "VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
            (plan["code"], period, provider_plan_id,
             int(round(float(price) * 100)) if price else None,
             days, actor, _now()))


def provider_plan_versions(conn, plan_code: str | None = None) -> list[dict]:
    query = "SELECT * FROM provider_plan_versions "
    params = []
    if plan_code:
        query += "WHERE plan_code = ? "
        params.append(plan_code)
    rows = conn.execute(query + "ORDER BY id ASC", params).fetchall()
    return [dict(r) for r in rows]


def create_subscription_plan(conn, fields: dict, *,
                             actor: str = "platform_admin") -> dict | None:
    code = str(fields.get("code") or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9\-_]{1,40}", code):
        return None
    if _plan_row(conn, code) is not None:
        return None
    cleaned = _validate_plan_fields(conn, fields)
    if cleaned is None or not cleaned.get("name_ar"):
        return None
    columns = ["code", "created_at", "updated_at", "sort"]
    values = [code, _now(), _now(), 100]
    for key, value in cleaned.items():
        columns.append(key); values.append(value)
    conn.execute(
        f"INSERT INTO subscription_plans ({', '.join(columns)}) "
        f"VALUES ({', '.join('?' for _ in values)})", values)
    log_admin_action(conn, "plan_created", "subscription_plan", None,
                     {"code": code}, actor=actor)
    plan = get_subscription_plan(conn, code)
    _record_provider_plan_versions(conn, plan, actor=actor)
    return plan


def update_subscription_plan(conn, code: str, fields: dict, *,
                             actor: str = "platform_admin") -> dict | None:
    code = (code or "").strip().lower()
    existing = _plan_row(conn, code)
    if existing is None:
        return None
    cleaned = _validate_plan_fields(conn, fields)
    if cleaned is None:
        return None
    # External plan ids are bound to a fixed price + period. A
    # price/duration change on a period that already has an
    # external plan requires a NEW external plan id for that
    # period; the old version is retained, never edited in place.
    for period, id_key, price_key in (
            ("monthly", "moyasar_plan_id_monthly", "price_monthly_sar"),
            ("annual", "moyasar_plan_id_annual", "price_annual_sar")):
        old_id = str(existing.get(id_key) or "").strip()
        if not old_id:
            continue
        price_changed = (price_key in cleaned
                         and cleaned[price_key] != existing.get(price_key))
        duration_changed = ("duration_days" in cleaned
                            and cleaned["duration_days"]
                            != existing.get("duration_days"))
        if price_changed or duration_changed:
            new_id = str(cleaned.get(id_key) or "").strip()
            if not new_id or new_id == old_id:
                return None
    if cleaned:
        assignments = ", ".join(f"{k} = ?" for k in cleaned)
        conn.execute(
            f"UPDATE subscription_plans SET {assignments}, "
            "updated_at = ? WHERE code = ?",
            [*cleaned.values(), _now(), code])
    log_admin_action(conn, "plan_updated", "subscription_plan", None,
                     {"code": code, "fields": sorted(cleaned)},
                     actor=actor)
    plan = get_subscription_plan(conn, code)
    _record_provider_plan_versions(conn, plan, actor=actor)
    return plan


def _invoice_view(row) -> dict:
    invoice = dict(row)
    # A due invoice past its due date reads as overdue.
    if invoice.get("status") == "due" and invoice.get("due_at"):
        due = _parse_ts(invoice["due_at"])
        if due and due < datetime.now(timezone.utc):
            invoice["status"] = "overdue"
    return invoice


def list_invoices(conn, *, status: str | None = None,
                  company_id: int | None = None) -> list[dict]:
    query = ("SELECT i.*, c.name AS company_name FROM invoices i "
             "JOIN companies c ON c.id = i.company_id WHERE 1 = 1")
    params = []
    if company_id is not None:
        query += " AND i.company_id = ?"; params.append(company_id)
    rows = conn.execute(query + " ORDER BY i.id DESC", params).fetchall()
    invoices = [_invoice_view(r) for r in rows]
    if status:
        invoices = [i for i in invoices if i["status"] == status]
    return invoices


def recorded_revenue(conn) -> list[dict]:
    """Manually recorded paid invoices only -- administrative records,
    not electronic collection."""
    rows = conn.execute(
        "SELECT currency, COALESCE(SUM(amount), 0) AS total, "
        "COUNT(*) AS invoices FROM invoices WHERE status = 'paid' "
        "GROUP BY currency ORDER BY currency").fetchall()
    return [{"currency": dict(r)["currency"],
             "total": float(dict(r)["total"] or 0),
             "invoices": int(dict(r)["invoices"] or 0)} for r in rows]


def create_invoice(conn, fields: dict, *,
                   actor: str = "platform_admin") -> dict | None:
    try:
        company_id = int(fields.get("company_id"))
    except (TypeError, ValueError):
        return None
    if company_profile(conn, company_id) is None:
        return None
    plan_code = str(fields.get("plan_code") or "").strip()
    if plan_code and _plan_row(conn, plan_code) is None:
        return None
    amount = _clean_number(fields.get("amount"))
    if amount is False or amount is None:
        return None
    status = str(fields.get("status") or "draft").strip()
    if status not in INVOICE_STATUSES or status == "paid":
        return None
    issued_at = str(fields.get("issued_at") or _now()).strip()
    due_at = fields.get("due_at") or None
    if _parse_ts(issued_at) is None or (
            due_at and _parse_ts(due_at) is None):
        return None
    currency = str(fields.get("currency") or "SAR").strip().upper()[:8]
    number = str(fields.get("invoice_number") or "").strip()
    if number:
        clash = conn.execute(
            "SELECT id FROM invoices WHERE invoice_number = ?",
            (number,)).fetchone()
        if clash is not None:
            return None
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM invoices").fetchone()
        number = f"INV-{stamp}-{int(dict(count)['n'] or 0) + 1:04d}"
        while conn.execute(
                "SELECT id FROM invoices WHERE invoice_number = ?",
                (number,)).fetchone() is not None:
            number += "X"
    cur = conn.execute(
        "INSERT INTO invoices (invoice_number, company_id, plan_code, "
        "amount, currency, issued_at, due_at, status, recorded_by, "
        "notes, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (number, company_id, plan_code, amount, currency, issued_at,
         due_at, status, actor,
         str(fields.get("notes") or "")[:500], _now(), _now()))
    invoice_id = cur.lastrowid
    log_admin_action(conn, "invoice_created", "invoice", invoice_id,
                     {"invoice_number": number, "company_id": company_id,
                      "amount": amount, "currency": currency},
                     actor=actor)
    row = conn.execute("SELECT * FROM invoices WHERE id = ?",
                       (invoice_id,)).fetchone()
    return _invoice_view(row) if row else None


def update_invoice(conn, invoice_id: int, fields: dict, *,
                   actor: str = "platform_admin") -> dict | None:
    row = conn.execute("SELECT * FROM invoices WHERE id = ?",
                       (invoice_id,)).fetchone()
    if row is None:
        return None
    invoice = dict(row)
    status = str(fields.get("status") or invoice["status"]).strip()
    if status not in INVOICE_STATUSES:
        return None
    if invoice["status"] == "cancelled" and status != "cancelled":
        return None
    paid_at = invoice.get("paid_at")
    method = str(fields.get("payment_method")
                 or invoice.get("payment_method") or "")[:80]
    reference = str(fields.get("payment_reference")
                    or invoice.get("payment_reference") or "")[:200]
    if status == "paid":
        if not method:
            return None
        paid_at = str(fields.get("paid_at") or _now()).strip()
        if _parse_ts(paid_at) is None:
            return None
    conn.execute(
        "UPDATE invoices SET status = ?, payment_method = ?, "
        "payment_reference = ?, paid_at = ?, recorded_by = ?, "
        "updated_at = ? WHERE id = ?",
        (status, method, reference, paid_at, actor, _now(), invoice_id))
    log_admin_action(
        conn, "invoice_payment_recorded" if status == "paid"
        else "invoice_status", "invoice", invoice_id,
        {"status": status, "payment_method": method,
         "payment_reference": reference, "paid_at": paid_at},
        actor=actor)
    row = conn.execute("SELECT * FROM invoices WHERE id = ?",
                       (invoice_id,)).fetchone()
    return _invoice_view(row) if row else None


def company_subscription_view(conn, company_id: int,
                              now: str | None = None) -> dict | None:
    """Own subscription only: plan, window, limits, usage, invoices,
    history and expiry warning. Companies cannot edit any of it."""
    profile = company_profile(conn, company_id)
    if profile is None:
        return None
    plan = get_subscription_plan(conn, profile.get("subscription_plan"))
    used = subscription_usage(conn, profile)
    max_requests = plan.get("max_requests") if plan else None
    users_row = conn.execute(
        "SELECT COUNT(*) AS n FROM users WHERE company_id = ?",
        (company_id,)).fetchone()
    state = subscription_state(profile, now)
    return {
        "company_id": company_id,
        "company_name": profile.get("name"),
        "company_status": profile.get("status"),
        "plan": plan,
        "plan_code": profile.get("subscription_plan"),
        "subscription_status": profile.get("subscription_status"),
        "provider_subscription_status": profile.get(
            "provider_subscription_status") or "",
        "cancel_at_period_end": bool(
            profile.get("cancel_at_period_end")),
        "subscription_state": state,
        "started_at": profile.get("subscription_started_at"),
        "expires_at": profile.get("subscription_expires_at"),
        "expiring_soon": state == "expiring_soon",
        "expired": state == "expired",
        "requests_received": used,
        "requests_limit": max_requests,
        "requests_remaining": (max(0, int(max_requests) - used)
                               if max_requests is not None else None),
        "users_count": int(dict(users_row)["n"] or 0),
        "users_limit": plan.get("max_users") if plan else None,
        "invoices": list_invoices(conn, company_id=company_id),
        "history": subscription_history(conn, company_id),
    }


def lead_specialty_slug(lead: dict) -> str:
    return (lead.get("distribution_specialty")
            or CATEGORY_TO_SPECIALTY.get(lead.get("category") or "", "other"))


def _lead_assignments(conn, lead_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT la.*, c.name AS company_name, c.status AS company_status "
        "FROM lead_assignments la JOIN companies c ON c.id = la.company_id "
        "WHERE la.lead_id = ? ORDER BY la.id ASC", (lead_id,)).fetchall()
    return [dict(r) for r in rows]


def _admin_lead_view(conn, lead: dict) -> dict:
    lead = dict(lead)
    raw = lead.get("ai_analysis")
    if isinstance(raw, str) and raw:
        try:
            lead["ai_analysis"] = json.loads(raw)
        except (ValueError, TypeError):
            lead["ai_analysis"] = None
    elif not raw:
        lead["ai_analysis"] = None
    lead["specialty"] = lead_specialty_slug(lead)
    lead["assignments"] = _lead_assignments(conn, lead["id"])
    lead["assigned_count"] = len(lead["assignments"])
    # Consent scope, explicit: who may receive this customer's data.
    if (lead.get("request_type") or "service") == "consultation":
        scope = "private_consultation_no_sharing"
    elif not lead.get("consent_given"):
        scope = "no_consent_platform_only"
    elif (lead.get("request_type") == "complaint"
          and lead.get("target_company_id")):
        scope = "target_company_only"
    else:
        scope = "up_to_3_matching_companies"
    lead["consent_scope"] = scope
    return lead


def admin_leads(conn, *, search: str = "", city: str = "",
                specialty: str = "", request_type: str = "",
                priority: str = "", status: str = "",
                date_from: str = "", date_to: str = "") -> list[dict]:
    """All customer requests with search + filters. Status matches
    either the lead status or its distribution status."""
    rows = conn.execute("SELECT * FROM leads ORDER BY id DESC").fetchall()
    leads = [_admin_lead_view(conn, dict(r)) for r in rows]
    needle = (search or "").strip().lower()
    def keep(lead):
        if needle and needle not in " ".join(str(lead.get(k) or "")
                for k in ("name", "phone", "company", "service",
                          "details", "category")).lower() \
                and needle != str(lead["id"]):
            return False
        if city and (lead.get("city") or "") != city.strip():
            return False
        if specialty and lead["specialty"] != specialty.strip():
            return False
        if request_type and (lead.get("request_type") or "service") != request_type.strip():
            return False
        if priority and (lead.get("priority") or "") != priority.strip():
            return False
        if status and status.strip() not in (
                lead.get("status") or "",
                lead.get("distribution_status") or ""):
            return False
        created = str(lead.get("created_at") or "")
        if date_from and created < date_from.strip():
            return False
        if date_to and created > date_to.strip() + "T23:59:59":
            return False
        return True
    return [lead for lead in leads if keep(lead)]


def admin_lead_detail(conn, lead_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM leads WHERE id = ?",
                       (lead_id,)).fetchone()
    return _admin_lead_view(conn, dict(row)) if row else None


def platform_stats(conn, now: str | None = None) -> dict:
    """Real platform statistics from the database."""
    companies = admin_companies(conn, now=now)
    by_company_status = {s: 0 for s in COMPANY_STATUSES}
    for c in companies:
        by_company_status[c["status"]] = by_company_status.get(c["status"], 0) + 1
    leads = admin_leads(conn)
    def counts(key):
        out = {}
        for lead in leads:
            value = str(lead.get(key) or "") or "unknown"
            out[value] = out.get(value, 0) + 1
        return out
    assignments = [a for lead in leads for a in lead["assignments"]]
    accepted = sum(1 for a in assignments if a["status"] == "accepted")
    rejected = sum(1 for a in assignments if a["status"] == "rejected")
    responded = accepted + rejected
    durations = []
    for a in assignments:
        sent, resp = _parse_ts(a.get("sent_at")), _parse_ts(a.get("responded_at"))
        if sent and resp and resp >= sent:
            durations.append((resp - sent).total_seconds())
    distributed = sum(1 for lead in leads if lead["assigned_count"] > 0)
    return {
        "companies_total": len(companies),
        "companies_by_status": by_company_status,
        "leads_total": len(leads),
        "leads_by_specialty": counts("specialty"),
        "leads_by_city": counts("city"),
        "leads_by_priority": counts("priority"),
        "leads_by_request_type": counts("request_type"),
        "leads_distributed": distributed,
        "leads_undistributed": len(leads) - distributed,
        "assignments_total": len(assignments),
        "assignments_accepted": accepted,
        "assignments_rejected": rejected,
        "acceptance_rate": round(accepted / responded, 4) if responded else None,
        "rejection_rate": round(rejected / responded, 4) if responded else None,
        "avg_response_seconds": (round(sum(durations) / len(durations), 1)
                                 if durations else None),
        "processing_completed": sum(
            1 for a in assignments if a.get("processing_status") == "completed"),
        "processing_in_progress": sum(
            1 for a in assignments if a.get("processing_status") == "in_progress"),
        "subscriptions_expired": sum(
            1 for c in companies if c["subscription_state"] == "expired"),
        "subscriptions_expiring_soon": sum(
            1 for c in companies if c["subscription_state"] == "expiring_soon"),
        "pending_manual_review": sum(
            1 for lead in leads
            if lead.get("distribution_status") == "pending_manual_review"),
    }
