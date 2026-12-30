"""Phase 9: electronic payments (Moyasar), subscriptions, invoicing.

Sandbox/local first. Business model: customers use the platform and
request services / general consultations for free; service-provider
companies pay platform subscriptions only. The platform never
receives customer money for services and takes no commission on
service value in this phase. Plan prices/limits stay unapproved
(inactive / empty) until the platform admin approves them; nothing
commercial is invented here.

Provider facts implemented (Moyasar docs, docs.mysr.dev):
- Official subscriptions: POST /v1/subscriptions with plan_id; the
  hosted page checkout.moyasar.com/subscriptions/{id} collects the
  card + 3DS, saves it and activates. Activation is on the
  `subscription_active` webhook, never on the browser return page.
- `given_id` is the idempotency key; a token becomes active after
  3DS for renewals. Subscription methods: creditcard, applepay,
  samsungpay with save_card (not stcpay/googlepay).
- Amounts are in halalas. pk_ keys are for the frontend, sk_ keys
  server-only with HTTP Basic Auth.
- Webhooks carry a `secret_token` compared in constant time (not
  HMAC); the payment/subscription is re-fetched server-side before
  anything is activated.
- Refund: POST /v1/payments/{id}/refund.
Card data is never stored here; only a safe method label such as
"mada •••• 1234" may be kept when the provider returns it.

The provider layer is independent from subscription logic so another
provider can be added without rebuilding subscriptions/invoices.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import threading
import zlib
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

import tenancy

PROVIDER_NAME = "moyasar"
CURRENCY = "SAR"
PERIOD_DAYS = {"monthly": 30, "annual": 365}
# Subscription-capable methods per Moyasar docs. A method is only
# ever *shown* when explicitly enabled in the environment after the
# merchant account actually enables it.
SUBSCRIPTION_METHODS = ("creditcard", "applepay", "samsungpay")
METHOD_LABELS = {
    "creditcard": {"ar": "مدى / Visa / Mastercard", "en": "mada / Visa / Mastercard",
                   "zh": "mada / Visa / Mastercard"},
    "applepay": {"ar": "Apple Pay", "en": "Apple Pay", "zh": "Apple Pay"},
    "samsungpay": {"ar": "Samsung Pay", "en": "Samsung Pay", "zh": "Samsung Pay"},
}
TERMS_VERSION = "v1"
# Native Moyasar subscription statuses, stored separately from the
# internal subscription_status. See tenancy.PROVIDER_ELIGIBILITY
# for the routing rule of each status. past_due is never treated
# as fully paid.
PROVIDER_SUBSCRIPTION_STATUSES = tenancy.PROVIDER_SUBSCRIPTION_STATUSES
# Only methods that can save a payment method and renew are ever
# offered in the subscription journey. stcpay/googlepay cannot be
# saved for renewal and are excluded even if enabled elsewhere.
RENEWAL_CAPABLE_METHODS = SUBSCRIPTION_METHODS
NON_RENEWABLE_METHODS = ("stcpay", "googlepay", "samsungpay_wallet")
MADA_RENEWAL_NOTE = {
    "ar": ("ملاحظة تشغيلية: يجب تأكيد دعم التجديد التلقائي عبر مدى "
           "مع Moyasar لحساب التاجر قبل الإطلاق."),
    "en": ("Operational note: confirm automatic renewal support via "
           "mada with Moyasar for the merchant account before launch."),
    "zh": ("运营提示：上线前必须与 Moyasar 确认商户账户的 mada 自动续订支持。"),
}
SETTING_KEYS = ("vat_enabled", "vat_rate_percent", "seller_name",
                "seller_tax_number", "grace_days", "terms_version")


class PaymentError(Exception):
    """Safe, user-presentable payment failure (no secrets inside)."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse(value):
    return tenancy._parse_ts(value)


def _add_days(base_iso: str | None, days: int) -> str:
    base = _parse(base_iso) or datetime.now(timezone.utc)
    return (base + timedelta(days=days)).isoformat(timespec="seconds")


def sar_to_halalas(amount_sar: float) -> int:
    return int(round(float(amount_sar) * 100))


def halalas_to_sar(halalas: int) -> float:
    return round(int(halalas) / 100, 2)


# --- Environment / configuration ------------------------------------

def moyasar_env() -> str:
    return (os.getenv("MOYASAR_ENV") or "sandbox").strip().lower()


def _is_production_app() -> bool:
    return (os.getenv("APP_ENV") or "").strip().lower() == "production"


def moyasar_keys() -> tuple[str, str]:
    """(publishable, secret) for the selected environment.

    Live keys are refused outside a production app so a local/Sandbox
    run can never charge real money by accident.
    """
    env = moyasar_env()
    if env in ("live", "production"):
        if not _is_production_app():
            raise PaymentError(
                "live_keys_refused_locally",
                "Live Moyasar keys are refused outside production.")
        return (os.getenv("MOYASAR_LIVE_PUBLISHABLE_KEY", ""),
                os.getenv("MOYASAR_LIVE_SECRET_KEY", ""))
    publishable = os.getenv("MOYASAR_TEST_PUBLISHABLE_KEY", "")
    secret = os.getenv("MOYASAR_TEST_SECRET_KEY", "")
    if secret.startswith("sk_live") or publishable.startswith("pk_live"):
        raise PaymentError(
            "live_keys_refused_locally",
            "Live Moyasar keys are refused in Sandbox.")
    return publishable, secret


def webhook_secret() -> str:
    return os.getenv("MOYASAR_WEBHOOK_SECRET", "")


def enabled_methods() -> list[str]:
    """Only methods actually enabled for the merchant account, as
    declared in MOYASAR_ENABLED_METHODS. Nothing is shown merely
    because the provider supports it in theory."""
    raw = os.getenv("MOYASAR_ENABLED_METHODS", "")
    wanted = [m.strip().lower() for m in raw.split(",") if m.strip()]
    return [m for m in wanted if m in SUBSCRIPTION_METHODS]


# --- Schema (additive, SQLite/Postgres) ------------------------------

_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS checkout_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL REFERENCES companies(id),
        plan_code TEXT NOT NULL,
        billing_period TEXT NOT NULL,
        amount_halalas INTEGER NOT NULL,
        currency TEXT NOT NULL DEFAULT 'SAR',
        status TEXT NOT NULL DEFAULT 'pending',
        provider TEXT NOT NULL DEFAULT 'moyasar',
        provider_subscription_id TEXT DEFAULT '',
        checkout_url TEXT DEFAULT '',
        given_id TEXT NOT NULL UNIQUE,
        terms_accepted_at TEXT,
        terms_version TEXT DEFAULT '',
        invoice_id INTEGER,
        transaction_id INTEGER,
        created_at TEXT NOT NULL,
        updated_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS payment_transactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL REFERENCES companies(id),
        plan_code TEXT NOT NULL DEFAULT '',
        billing_period TEXT NOT NULL DEFAULT 'monthly',
        amount_halalas INTEGER NOT NULL DEFAULT 0,
        refunded_halalas INTEGER NOT NULL DEFAULT 0,
        currency TEXT NOT NULL DEFAULT 'SAR',
        status TEXT NOT NULL DEFAULT 'pending',
        provider TEXT NOT NULL DEFAULT 'moyasar',
        provider_payment_id TEXT DEFAULT '',
        provider_subscription_id TEXT DEFAULT '',
        given_id TEXT DEFAULT '',
        payment_method TEXT DEFAULT '',
        method_label TEXT DEFAULT '',
        failure_reason TEXT DEFAULT '',
        invoice_id INTEGER,
        checkout_session_id INTEGER,
        is_renewal INTEGER NOT NULL DEFAULT 0,
        paid_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS webhook_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        provider TEXT NOT NULL DEFAULT 'moyasar',
        event_id TEXT NOT NULL,
        event_type TEXT NOT NULL DEFAULT '',
        provider_payment_id TEXT DEFAULT '',
        provider_subscription_id TEXT DEFAULT '',
        payload_hash TEXT DEFAULT '',
        status TEXT NOT NULL DEFAULT 'received',
        reason TEXT DEFAULT '',
        event_created_at TEXT,
        received_at TEXT NOT NULL,
        processed_at TEXT,
        UNIQUE (provider, event_id)
    )""",
    """CREATE TABLE IF NOT EXISTS refund_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL REFERENCES companies(id),
        transaction_id INTEGER NOT NULL REFERENCES payment_transactions(id),
        invoice_id INTEGER,
        amount_halalas INTEGER NOT NULL,
        reason TEXT DEFAULT '',
        status TEXT NOT NULL DEFAULT 'requested',
        reviewed_by TEXT DEFAULT '',
        reviewed_at TEXT,
        review_reason TEXT DEFAULT '',
        provider_refund_id TEXT DEFAULT '',
        executed_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS payment_settings (
        key TEXT PRIMARY KEY,
        value TEXT DEFAULT '',
        updated_by TEXT DEFAULT '',
        updated_at TEXT
    )""",
    # Phase 9 review: one row per billing cycle. A cycle is
    # collected at most once; duplicate webhooks for the same
    # cycle/payment never extend the subscription twice.
    """CREATE TABLE IF NOT EXISTS billing_cycles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL REFERENCES companies(id),
        provider TEXT NOT NULL DEFAULT 'moyasar',
        provider_subscription_id TEXT NOT NULL DEFAULT '',
        provider_cycle_id TEXT NOT NULL DEFAULT '',
        cycle_sequence INTEGER,
        plan_code TEXT NOT NULL DEFAULT '',
        billing_period TEXT NOT NULL DEFAULT 'monthly',
        amount_halalas INTEGER NOT NULL DEFAULT 0,
        currency TEXT NOT NULL DEFAULT 'SAR',
        status TEXT NOT NULL DEFAULT 'pending',
        transaction_id INTEGER,
        invoice_id INTEGER,
        period_start TEXT,
        period_end TEXT,
        collected_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT
    )""",
    # Append-only financial history. No UI/API deletes these rows.
    """CREATE TABLE IF NOT EXISTS payment_history_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL REFERENCES companies(id),
        transaction_id INTEGER,
        invoice_id INTEGER,
        event_type TEXT NOT NULL,
        amount_halalas INTEGER,
        currency TEXT NOT NULL DEFAULT 'SAR',
        provider_reference TEXT DEFAULT '',
        actor TEXT NOT NULL DEFAULT 'payment_system',
        reason TEXT DEFAULT '',
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS company_payment_notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_id INTEGER NOT NULL REFERENCES companies(id),
        kind TEXT NOT NULL,
        ref TEXT NOT NULL DEFAULT '',
        transaction_id INTEGER,
        is_read INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        read_at TEXT,
        UNIQUE (company_id, kind, ref)
    )""",
]

_EXTRA_COLUMNS = {
    "companies": {
        "moyasar_subscription_id": "TEXT DEFAULT ''",
        "payment_method_label": "TEXT DEFAULT ''",
        "next_renewal_at": "TEXT",
        "grace_until": "TEXT",
        "auto_renew": "INTEGER DEFAULT 0",
        # Phase 9 review: native provider status, separate from
        # the internal subscription_status.
        "provider_subscription_status": "TEXT DEFAULT ''",
        "provider_status_updated_at": "TEXT",
        "provider_status_event_at": "TEXT",
        "cancel_at_period_end": "INTEGER DEFAULT 0",
        "subscription_canceled_at": "TEXT",
    },
    "payment_transactions": {
        "billing_cycle_id": "TEXT DEFAULT ''",
        "cycle_sequence": "INTEGER",
        "period_start": "TEXT",
        "period_end": "TEXT",
        "provider_status": "TEXT DEFAULT ''",
    },
    "checkout_sessions": {
        "provider_status": "TEXT DEFAULT ''",
    },
    "subscription_plans": {
        "moyasar_plan_id_monthly": "TEXT DEFAULT ''",
        "moyasar_plan_id_annual": "TEXT DEFAULT ''",
    },
    "invoices": {
        "subtotal_amount": "REAL",
        "tax_amount": "REAL",
        "tax_rate_percent": "REAL",
        "billing_period": "TEXT DEFAULT ''",
        "duration_days": "INTEGER",
        "payment_transaction_id": "INTEGER",
        "seller_name": "TEXT DEFAULT ''",
        "seller_tax_number": "TEXT DEFAULT ''",
        "buyer_name": "TEXT DEFAULT ''",
        "refunded_amount": "REAL DEFAULT 0",
        "period_start": "TEXT",
        "period_end": "TEXT",
        "billing_cycle_id": "TEXT DEFAULT ''",
    },
}


_READY_KEYS: set[str] = set()
_INIT_LOCK = threading.Lock()


def mark_initialized(key: str) -> None:
    if key:
        _READY_KEYS.add(key)


def init_payments(conn, force: bool = False) -> None:
    """Additive only; safe on SQLite locally and Neon in production.

    Once per process/database for app connections (see
    tenancy.init_tenancy); raw connections always run.
    """
    key = getattr(conn, "_schema_key", None)
    if key and not force and key in _READY_KEYS:
        return
    with _INIT_LOCK:
        if key and not force and key in _READY_KEYS:
            return
        _init_payments(conn)
        if key:
            _READY_KEYS.add(key)


def _init_payments(conn) -> None:
    tenancy.init_tenancy(conn)
    execute_script = getattr(conn, "execute_script", None)
    statements = list(_SCHEMA)
    if getattr(conn, "pg", False):
        statements += [
            f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {ddl}"
            for table, columns in _EXTRA_COLUMNS.items()
            for column, ddl in columns.items()]
    # One transaction per provider payment, one row per provider
    # billing cycle (partial indexes; SQLite/Postgres compatible).
    statements += [
        "CREATE UNIQUE INDEX IF NOT EXISTS "
        "uq_payment_transactions_provider_payment "
        "ON payment_transactions (provider_payment_id) "
        "WHERE provider_payment_id <> ''",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_billing_cycles_provider "
        "ON billing_cycles (provider_subscription_id, provider_cycle_id) "
        "WHERE provider_cycle_id <> ''",
    ]
    if execute_script is not None:
        execute_script(statements)
    else:
        for statement in statements:
            conn.execute(statement)
    if not getattr(conn, "pg", False):
        for table, columns in _EXTRA_COLUMNS.items():
            cols = [r[1] for r in conn.execute(
                f"PRAGMA table_info({table})").fetchall()]
            missing = [
                f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"
                for column, ddl in columns.items() if column not in cols]
            if execute_script is not None:
                execute_script(missing)
            else:
                for statement in missing:
                    conn.execute(statement)


# --- Settings (admin-configured; nothing assumed) --------------------

def get_settings(conn) -> dict:
    rows = conn.execute("SELECT key, value FROM payment_settings").fetchall()
    stored = {dict(r)["key"]: dict(r)["value"] for r in rows}
    settings = {key: stored.get(key, "") for key in SETTING_KEYS}
    settings["vat_enabled"] = settings["vat_enabled"] in ("1", "true")
    try:
        settings["vat_rate_percent"] = (
            float(settings["vat_rate_percent"])
            if settings["vat_rate_percent"] not in ("", None) else None)
    except ValueError:
        settings["vat_rate_percent"] = None
    try:
        settings["grace_days"] = (
            int(settings["grace_days"])
            if settings["grace_days"] not in ("", None) else None)
    except ValueError:
        settings["grace_days"] = None
    settings["terms_version"] = settings["terms_version"] or TERMS_VERSION
    return settings


def update_settings(conn, fields: dict, *, actor: str) -> dict:
    """Platform-admin only (enforced at the API layer). VAT rate and
    grace period are never assumed: they stay unset until approved."""
    cleaned = {}
    if "vat_enabled" in fields:
        cleaned["vat_enabled"] = "1" if fields["vat_enabled"] else "0"
    if "vat_rate_percent" in fields:
        value = fields["vat_rate_percent"]
        if value in ("", None):
            cleaned["vat_rate_percent"] = ""
        else:
            try:
                rate = float(value)
            except (TypeError, ValueError):
                raise PaymentError("invalid_vat_rate")
            if rate < 0 or rate > 100:
                raise PaymentError("invalid_vat_rate")
            cleaned["vat_rate_percent"] = str(rate)
    if "grace_days" in fields:
        value = fields["grace_days"]
        if value in ("", None):
            cleaned["grace_days"] = ""
        else:
            try:
                days = int(value)
            except (TypeError, ValueError):
                raise PaymentError("invalid_grace_days")
            if days < 0 or days > 90:
                raise PaymentError("invalid_grace_days")
            cleaned["grace_days"] = str(days)
    for key in ("seller_name", "seller_tax_number", "terms_version"):
        if key in fields:
            cleaned[key] = str(fields[key] or "").strip()[:200]
    for key, value in cleaned.items():
        conn.execute(
            "INSERT INTO payment_settings (key, value, updated_by, "
            "updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value, "
            "updated_by = excluded.updated_by, "
            "updated_at = excluded.updated_at",
            (key, value, actor, _now()))
    tenancy.log_admin_action(conn, "payment_settings_updated",
                             "payment_settings", None,
                             {"fields": sorted(cleaned)}, actor=actor)
    return get_settings(conn)


def compute_amounts(conn, price_sar: float) -> dict:
    """Plan price is the pre-tax subtotal. VAT is added only when
    the admin enabled it AND approved a rate; otherwise tax is 0
    and no rate is claimed."""
    settings = get_settings(conn)
    subtotal_halalas = sar_to_halalas(price_sar)
    tax_halalas = 0
    rate = None
    if settings["vat_enabled"] and settings["vat_rate_percent"] is not None:
        rate = settings["vat_rate_percent"]
        tax_halalas = int(round(subtotal_halalas * rate / 100))
    return {
        "subtotal_halalas": subtotal_halalas,
        "tax_halalas": tax_halalas,
        "tax_rate_percent": rate,
        "total_halalas": subtotal_halalas + tax_halalas,
        "seller_name": settings["seller_name"],
        "seller_tax_number": settings["seller_tax_number"],
    }


# --- Providers --------------------------------------------------------

class MoyasarProvider:
    """Real Moyasar API client (server-side only, Basic Auth with
    the secret key). Never called with live keys locally."""

    name = PROVIDER_NAME
    base_url = "https://api.moyasar.com/v1"

    def __init__(self, secret_key: str | None = None, timeout: int = 20):
        if secret_key is None:
            _, secret_key = moyasar_keys()
        self._secret = secret_key or ""
        self.timeout = timeout

    def _request(self, method: str, path: str, payload: dict | None = None):
        if not self._secret:
            raise PaymentError("provider_not_configured",
                               "Moyasar Sandbox keys are not configured.")
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(
            self.base_url + path, data=data, method=method,
            headers={
                "Authorization": "Basic " + base64.b64encode(
                    (self._secret + ":").encode()).decode(),
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "saudi-business-ai/0.1",
            })
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            # Safe error only: status code, never keys or card data.
            raise PaymentError(f"provider_http_{exc.code}",
                               "Payment provider rejected the request.")
        except (urllib.error.URLError, TimeoutError, OSError):
            raise PaymentError("provider_unavailable",
                               "Payment provider is unavailable; retry.")

    def create_subscription_checkout(self, *, given_id, provider_plan_id,
                                     amount_halalas, currency, callback_url,
                                     metadata):
        if not provider_plan_id:
            raise PaymentError(
                "provider_plan_not_configured",
                "Moyasar plan_id is not configured for this plan/period.")
        result = self._request("POST", "/subscriptions", {
            "plan_id": provider_plan_id,
            "given_id": given_id,
            "callback_url": callback_url,
            "metadata": metadata,
        })
        sub_id = str(result.get("id") or "")
        return {
            "provider_subscription_id": sub_id,
            "checkout_url": (result.get("url")
                             or f"https://checkout.moyasar.com/subscriptions/{sub_id}"),
            "status": result.get("status") or "pending",
        }

    def fetch_payment(self, payment_id: str) -> dict:
        return self._request("GET", f"/payments/{payment_id}")

    def fetch_subscription(self, subscription_id: str) -> dict:
        return self._request("GET", f"/subscriptions/{subscription_id}")

    def refund(self, payment_id: str, amount_halalas: int, reason: str = ""):
        return self._request("POST", f"/payments/{payment_id}/refund",
                             {"amount": int(amount_halalas)})

    def cancel_subscription(self, subscription_id: str) -> dict:
        # The cancel endpoint must be confirmed against the real
        # Moyasar Sandbox/account before use; do not guess an API.
        raise PaymentError(
            "provider_cancel_not_configured",
            "Confirm the Moyasar subscription cancel endpoint in "
            "Sandbox before enabling cancellation.")


class FakeMoyasarProvider:
    """Local in-memory Moyasar simulator for tests/development only.

    It mimics the documented shapes (hosted subscription checkout,
    given_id idempotency, webhook + server re-fetch, refund) without
    any network or real money. It is NOT a Sandbox test: real
    Sandbox verification still needs the owner's Moyasar test keys.
    """

    name = PROVIDER_NAME

    def __init__(self):
        self.subscriptions = {}
        self.payments = {}
        self.refunds = {}
        self.outage = False
        self._seq = 0

    def _next(self, prefix):
        self._seq += 1
        return f"{prefix}_fake_{self._seq:04d}"

    def _check(self):
        if self.outage:
            raise PaymentError("provider_unavailable",
                               "Payment provider is unavailable; retry.")

    def create_subscription_checkout(self, *, given_id, provider_plan_id,
                                     amount_halalas, currency, callback_url,
                                     metadata):
        self._check()
        for sub in self.subscriptions.values():
            if sub["given_id"] == given_id:  # idempotent replay
                return {"provider_subscription_id": sub["id"],
                        "checkout_url": sub["url"], "status": sub["status"]}
        sub_id = self._next("sub")
        payment_id = self._next("pay")
        cycle_id = self._next("cycle")
        sub = {
            "id": sub_id, "given_id": given_id, "status": "initiated",
            "amount": amount_halalas, "currency": currency,
            "plan_id": provider_plan_id, "metadata": dict(metadata),
            "url": f"https://checkout.moyasar.com/subscriptions/{sub_id}",
            "payment_id": payment_id,
            "current_period_start": None, "current_period_end": None,
            "next_billing_at": None,
            "latest_cycle": {
                "id": cycle_id, "sequence": 1,
                "amount": amount_halalas, "currency": currency,
                "status": "pending", "period_start": None,
                "period_end": None, "payment_id": payment_id},
        }
        self.subscriptions[sub_id] = sub
        self.payments[payment_id] = {
            "id": payment_id, "status": "initiated",
            "amount": amount_halalas, "currency": currency,
            "subscription_id": sub_id, "metadata": dict(metadata),
            "billing_cycle_id": cycle_id,
            "source": {"type": "creditcard", "company": "mada",
                       "number": "XXXX-XXXX-XXXX-1234"},
        }
        # HTTP 201 / initiated grants nothing by itself.
        return {"provider_subscription_id": sub_id,
                "checkout_url": sub["url"], "status": "initiated",
                "http_status": 201}

    # Test helpers: simulate the hosted page outcome.
    def _period_days(self, sub):
        period = (sub.get("metadata") or {}).get("billing_period")
        return PERIOD_DAYS.get(period, 30)

    def _collect_cycle(self, sub, payment):
        now = datetime.now(timezone.utc)
        days = self._period_days(sub)
        prev_end = _parse(sub.get("current_period_end"))
        start = prev_end if prev_end and prev_end > now else now
        end = start + timedelta(days=days)
        cycle = sub["latest_cycle"]
        cycle.update({"status": "paid",
                      "period_start": start.isoformat(timespec="seconds"),
                      "period_end": end.isoformat(timespec="seconds"),
                      "payment_id": payment["id"]})
        sub.update({"status": "active",
                    "current_period_start": cycle["period_start"],
                    "current_period_end": cycle["period_end"],
                    "next_billing_at": cycle["period_end"]})

    def simulate(self, subscription_id: str, outcome: str) -> dict:
        sub = self.subscriptions[subscription_id]
        payment = self.payments[sub["payment_id"]]
        if outcome == "paid":
            payment["status"] = "paid"
            payment.pop("message", None)
            self._collect_cycle(sub, payment)
        elif outcome == "failed":
            # Declined first signup: subscription stays initiated
            # (documented Moyasar behaviour), payment_failed.
            sub["status"] = "initiated"
            sub["failure_reason"] = "card_declined"
            payment["status"] = "failed"
            payment["message"] = "Card declined (simulated)"
            sub["latest_cycle"]["status"] = "failed"
        elif outcome == "pending":
            sub["status"] = "initiated"
            payment["status"] = "initiated"
        elif outcome in PROVIDER_SUBSCRIPTION_STATUSES:
            sub["status"] = outcome
        return sub

    def simulate_renewal(self, subscription_id: str, outcome: str) -> dict:
        """Renewal charge on the saved token.

        A failed renewal moves the subscription to past_due with a
        new unpaid cycle; a later successful retry collects that
        same cycle (same sequence/id), never a second extension.
        """
        sub = self.subscriptions[subscription_id]
        cycle = sub["latest_cycle"]
        if sub["status"] == "past_due" and cycle["status"] != "paid":
            pass  # retry collects the same unpaid cycle
        else:
            cycle = {"id": self._next("cycle"),
                     "sequence": int(cycle.get("sequence") or 1) + 1,
                     "amount": sub["amount"],
                     "currency": sub["currency"], "status": "pending",
                     "period_start": sub.get("current_period_end"),
                     "period_end": None, "payment_id": None}
            sub["latest_cycle"] = cycle
        payment_id = self._next("pay")
        payment = {
            "id": payment_id,
            "status": "paid" if outcome == "paid" else "failed",
            "amount": sub["amount"], "currency": sub["currency"],
            "subscription_id": subscription_id,
            "metadata": dict(sub["metadata"]),
            "billing_cycle_id": cycle["id"],
            "source": {"type": "creditcard", "company": "mada",
                       "number": "XXXX-XXXX-XXXX-1234"},
        }
        self.payments[payment_id] = payment
        sub["payment_id"] = payment_id
        cycle["payment_id"] = payment_id
        if outcome == "paid":
            self._collect_cycle(sub, payment)
        else:
            payment["message"] = "Renewal declined (simulated)"
            cycle["status"] = "failed"
            sub["status"] = "past_due"
            sub["failure_reason"] = "renewal_declined"
        return payment

    def cancel_subscription(self, subscription_id: str) -> dict:
        self._check()
        sub = self.subscriptions.get(subscription_id)
        if sub is None:
            raise PaymentError("provider_http_404",
                               "Subscription not found.")
        sub["status"] = "canceled"
        sub["next_billing_at"] = None
        return dict(sub)

    def fetch_payment(self, payment_id: str) -> dict:
        self._check()
        if payment_id not in self.payments:
            raise PaymentError("provider_http_404", "Payment not found.")
        return dict(self.payments[payment_id])

    def fetch_subscription(self, subscription_id: str) -> dict:
        self._check()
        if subscription_id not in self.subscriptions:
            raise PaymentError("provider_http_404", "Subscription not found.")
        sub = dict(self.subscriptions[subscription_id])
        payment = self.payments.get(sub["payment_id"], {})
        sub["payment"] = dict(payment)
        return sub

    def refund(self, payment_id: str, amount_halalas: int, reason: str = ""):
        self._check()
        payment = self.payments.get(payment_id)
        if payment is None or payment["status"] not in (
                "paid", "partially_refunded"):
            raise PaymentError("refund_not_allowed",
                               "Only a paid payment can be refunded.")
        already = int(payment.get("refunded") or 0)
        if amount_halalas <= 0 or \
                already + amount_halalas > int(payment["amount"]):
            raise PaymentError("invalid_refund_amount")
        refund_id = self._next("ref")
        self.refunds[refund_id] = {"id": refund_id, "payment_id": payment_id,
                                   "amount": amount_halalas}
        payment["refunded"] = already + amount_halalas
        payment["status"] = ("refunded"
                             if payment["refunded"] >= int(payment["amount"])
                             else "partially_refunded")
        return {"id": refund_id, "status": payment["status"],
                "amount": amount_halalas}


def default_provider():
    """Fake only when explicitly requested outside production."""
    if os.getenv("MOYASAR_FAKE") == "1" and not _is_production_app():
        return FakeMoyasarProvider()
    return MoyasarProvider()


# --- Helpers ----------------------------------------------------------

def _row(conn, query, params=()):
    row = conn.execute(query, params).fetchone()
    return dict(row) if row else None


def _notify(conn, company_id, kind, ref, transaction_id=None):
    conn.execute(
        "INSERT INTO company_payment_notifications (company_id, kind, "
        "ref, transaction_id, created_at) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT (company_id, kind, ref) DO NOTHING",
        (company_id, kind, str(ref), transaction_id, _now()))


def _history(conn, company_id, event_type, *, transaction_id=None,
             invoice_id=None, amount_halalas=None,
             provider_reference="", actor="payment_system", reason=""):
    """Append-only financial history; never deleted via UI/API."""
    conn.execute(
        "INSERT INTO payment_history_events (company_id, "
        "transaction_id, invoice_id, event_type, amount_halalas, "
        "currency, provider_reference, actor, reason, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (company_id, transaction_id, invoice_id, event_type,
         amount_halalas, CURRENCY, str(provider_reference or "")[:200],
         actor, str(reason or "")[:500], _now()))


def _internal_status_for(provider_status: str, company: dict,
                         *, cycle_collected: bool = False,
                         now: str | None = None) -> str | None:
    """Map native provider status to internal status.

    None means keep the current internal status (initiated grants
    nothing new; a previously paid period may still remain).
    """
    now_dt = _parse(now or _now())
    expires = _parse(company.get("subscription_expires_at"))
    paid_period_remains = bool(expires and now_dt and expires > now_dt)
    if provider_status == "initiated":
        return None
    if provider_status == "trialing":
        return "trial"
    if provider_status == "active":
        # Active without a collected cycle is not fully paid.
        return "active" if cycle_collected else "past_due"
    if provider_status == "past_due":
        return "past_due"
    if provider_status == "paused":
        return "paused"
    if provider_status == "canceled":
        # Access until the paid period ends.
        if paid_period_remains and company.get("subscription_status") \
                in ("active", "trial"):
            return company["subscription_status"]
        return "cancelled"
    if provider_status == "expired":
        return "expired"
    return None


def sync_provider_status(conn, company_id: int, provider_status: str, *,
                         subscription: dict | None = None,
                         cycle_collected: bool = False,
                         event_created_at: str | None = None,
                         actor: str = "payment_system") -> dict:
    """Store native provider status separately and derive the
    internal status. Out-of-order older events never overwrite a
    newer provider status."""
    provider_status = str(provider_status or "").lower()
    if provider_status not in PROVIDER_SUBSCRIPTION_STATUSES:
        return {"result": "ignored_unknown_provider_status"}
    company = tenancy.company_profile(conn, company_id)
    if company is None:
        return {"result": "company_not_found"}
    event_dt = _parse(event_created_at)
    stored_event_dt = _parse(company.get("provider_status_event_at"))
    if event_dt and stored_event_dt and event_dt < stored_event_dt:
        return {"result": "ignored_old_event",
                "provider_status": company.get(
                    "provider_subscription_status")}
    internal = _internal_status_for(
        provider_status, company, cycle_collected=cycle_collected)
    updates = ["provider_subscription_status = ?",
               "provider_status_updated_at = ?"]
    params = [provider_status, _now()]
    if event_created_at:
        updates.append("provider_status_event_at = ?")
        params.append(event_created_at)
    if internal is not None:
        updates.append("subscription_status = ?")
        params.append(internal)
    if provider_status == "canceled":
        updates += ["cancel_at_period_end = 1", "auto_renew = 0",
                    "next_renewal_at = NULL",
                    "subscription_canceled_at = COALESCE("
                    "subscription_canceled_at, ?)"]
        params.append(_now())
    if provider_status in ("active", "trialing") and cycle_collected:
        updates += ["cancel_at_period_end = 0", "auto_renew = 1"]
    if subscription:
        period_end = subscription.get("current_period_end")
        if period_end and provider_status in ("trialing", "canceled"):
            updates.append("subscription_expires_at = ?")
            params.append(period_end)
        next_billing = subscription.get("next_billing_at")
        if next_billing and provider_status in ("active", "trialing"):
            updates.append("next_renewal_at = ?")
            params.append(next_billing)
    updates.append("updated_at = ?")
    params += [_now(), company_id]
    conn.execute(
        f"UPDATE companies SET {', '.join(updates)} WHERE id = ?",
        params)
    _history(conn, company_id, f"provider_status_{provider_status}",
             actor=actor,
             reason=f"internal={internal or 'unchanged'}")
    return {"result": "synced", "provider_status": provider_status,
            "internal_status": internal or company.get(
                "subscription_status")}


def _cycle_identity(tx: dict, payment: dict,
                    subscription: dict | None) -> tuple[str, int | None]:
    cycle = (subscription or {}).get("latest_cycle") or {}
    cycle_id = str(payment.get("billing_cycle_id")
                   or payment.get("cycle_id")
                   or cycle.get("id") or "")
    sequence = cycle.get("sequence")
    try:
        sequence = int(sequence) if sequence is not None else None
    except (TypeError, ValueError):
        sequence = None
    if not cycle_id:
        # Deterministic fallback tied to the specific transaction:
        # duplicate delivery maps to the same cycle row.
        cycle_id = f"payment:{payment.get('id') or tx['id']}"
    return cycle_id, sequence


def _ensure_cycle(conn, tx: dict, payment: dict,
                  subscription: dict | None = None) -> dict:
    cycle_id, sequence = _cycle_identity(tx, payment, subscription)
    sub_id = str(tx.get("provider_subscription_id")
                 or payment.get("subscription_id") or "")
    existing = _row(
        conn,
        "SELECT * FROM billing_cycles WHERE "
        "provider_subscription_id = ? AND provider_cycle_id = ?",
        (sub_id, cycle_id))
    if existing:
        return existing
    cycle = (subscription or {}).get("latest_cycle") or {}
    cur = conn.execute(
        "INSERT INTO billing_cycles (company_id, "
        "provider_subscription_id, provider_cycle_id, cycle_sequence, "
        "plan_code, billing_period, amount_halalas, currency, status, "
        "transaction_id, invoice_id, period_start, period_end, "
        "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, "
        "'pending', ?, ?, ?, ?, ?, ?)",
        (tx["company_id"], sub_id, cycle_id, sequence, tx["plan_code"],
         tx["billing_period"], tx["amount_halalas"], CURRENCY,
         tx["id"], tx.get("invoice_id"), cycle.get("period_start"),
         cycle.get("period_end"), _now(), _now()))
    conn.execute(
        "UPDATE payment_transactions SET billing_cycle_id = ?, "
        "cycle_sequence = ? WHERE id = ?",
        (cycle_id, sequence, tx["id"]))
    return _row(conn, "SELECT * FROM billing_cycles WHERE id = ?",
                (cur.lastrowid,))


def _safe_method_label(payment: dict) -> tuple[str, str]:
    source = payment.get("source") or {}
    method = str(source.get("type") or payment.get("payment_method") or "")
    company = str(source.get("company") or "")
    number = str(source.get("number") or "")
    last4 = number[-4:] if len(number) >= 4 and number[-4:].isdigit() else ""
    label = " ".join(x for x in (company or method,
                                 f"•••• {last4}" if last4 else "") if x)
    return method, label[:80]


def _safe_failure(payment: dict) -> str:
    message = str(payment.get("message") or payment.get("failure_reason")
                  or "payment_failed")
    # Strip anything that could look like a card number or secret.
    cleaned = "".join(c if not c.isdigit() else "•" for c in message)
    return cleaned[:200]


def available_plans(conn) -> list[dict]:
    """Only active plans with an approved price for a period can be
    bought. Unapproved commercial plans stay invisible to checkout."""
    plans = []
    for plan in tenancy.list_subscription_plans(conn, include_inactive=False):
        periods = {}
        if plan.get("price_monthly_sar"):
            periods["monthly"] = plan["price_monthly_sar"]
        if plan.get("price_annual_sar"):
            periods["annual"] = plan["price_annual_sar"]
        if periods:
            plans.append({**plan, "periods": periods,
                          "provider_plan_configured": {
                              "monthly": bool(plan.get(
                                  "moyasar_plan_id_monthly")),
                              "annual": bool(plan.get(
                                  "moyasar_plan_id_annual"))}})
    return plans


def _create_invoice_for(conn, *, company, plan_code, period, amounts,
                        transaction_id=None):
    invoice = tenancy.create_invoice(conn, {
        "company_id": company["id"], "plan_code": plan_code,
        "amount": halalas_to_sar(amounts["total_halalas"]),
        "currency": CURRENCY, "status": "due",
        "due_at": _add_days(_now(), 7),
    }, actor="payment_system")
    if invoice is None:
        raise PaymentError("invoice_failed")
    conn.execute(
        "UPDATE invoices SET subtotal_amount = ?, tax_amount = ?, "
        "tax_rate_percent = ?, billing_period = ?, duration_days = ?, "
        "payment_transaction_id = ?, seller_name = ?, "
        "seller_tax_number = ?, buyer_name = ?, updated_at = ? "
        "WHERE id = ?",
        (halalas_to_sar(amounts["subtotal_halalas"]),
         halalas_to_sar(amounts["tax_halalas"]),
         amounts["tax_rate_percent"], period, PERIOD_DAYS[period],
         transaction_id, amounts["seller_name"],
         amounts["seller_tax_number"], company.get("name") or "",
         _now(), invoice["id"]))
    return invoice["id"]


# --- Checkout ---------------------------------------------------------

def create_checkout(conn, company_id: int, *, plan_code: str,
                    billing_period: str, terms_accepted: bool,
                    provider, base_url: str = "") -> dict:
    """Server-side priced checkout. The client never sends an amount;
    price/plan/currency come from the database. Activation happens
    only after server-side verification (webhook / re-fetch)."""
    company = tenancy.company_profile(conn, company_id)
    if company is None:
        raise PaymentError("company_not_found")
    if company.get("status") != "active":
        raise PaymentError("company_not_approved",
                           "Only approved companies can subscribe.")
    if billing_period not in PERIOD_DAYS:
        raise PaymentError("invalid_period")
    if not terms_accepted:
        raise PaymentError("terms_not_accepted",
                           "Subscription terms must be accepted.")
    plan = tenancy.get_subscription_plan(conn, plan_code)
    if plan is None or not plan.get("is_active"):
        raise PaymentError("plan_not_available",
                           "Plan is not active or not approved.")
    price = (plan.get("price_monthly_sar") if billing_period == "monthly"
             else plan.get("price_annual_sar"))
    if not price or float(price) <= 0:
        raise PaymentError("price_not_approved",
                           "Plan price is not approved yet.")
    amounts = compute_amounts(conn, float(price))
    provider_plan_id = (plan.get("moyasar_plan_id_monthly")
                        if billing_period == "monthly"
                        else plan.get("moyasar_plan_id_annual")) or ""
    if isinstance(provider, MoyasarProvider) and not provider_plan_id:
        raise PaymentError(
            "provider_plan_not_configured",
            "Moyasar plan_id is not configured for this plan/period.")
    if provider_plan_id:
        version = _row(
            conn,
            "SELECT * FROM provider_plan_versions WHERE plan_code = ? "
            "AND billing_period = ? AND provider_plan_id = ? "
            "AND is_current = 1",
            (plan_code, billing_period, provider_plan_id))
        if version is not None and version.get("price_halalas") \
                is not None and int(version["price_halalas"]) != \
                amounts["subtotal_halalas"]:
            raise PaymentError(
                "plan_version_mismatch",
                "External plan price differs; create a new external "
                "plan version for the new price.")
    settings = get_settings(conn)
    given_id = uuid.uuid4().hex
    is_renewal = 1 if conn.execute(
        "SELECT 1 AS ok FROM payment_transactions WHERE company_id = ? "
        "AND status IN ('paid', 'partially_refunded') LIMIT 1",
        (company_id,)).fetchone() else 0
    cur = conn.execute(
        "INSERT INTO checkout_sessions (company_id, plan_code, "
        "billing_period, amount_halalas, currency, status, given_id, "
        "terms_accepted_at, terms_version, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?)",
        (company_id, plan_code, billing_period, amounts["total_halalas"],
         CURRENCY, given_id, _now(), settings["terms_version"],
         _now(), _now()))
    session_id = cur.lastrowid
    cur = conn.execute(
        "INSERT INTO payment_transactions (company_id, plan_code, "
        "billing_period, amount_halalas, currency, status, given_id, "
        "checkout_session_id, is_renewal, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?)",
        (company_id, plan_code, billing_period, amounts["total_halalas"],
         CURRENCY, given_id, session_id, is_renewal, _now(), _now()))
    transaction_id = cur.lastrowid
    invoice_id = _create_invoice_for(
        conn, company=company, plan_code=plan_code,
        period=billing_period, amounts=amounts,
        transaction_id=transaction_id)
    conn.execute(
        "UPDATE checkout_sessions SET invoice_id = ?, transaction_id = ? "
        "WHERE id = ?", (invoice_id, transaction_id, session_id))
    conn.execute(
        "UPDATE payment_transactions SET invoice_id = ? WHERE id = ?",
        (invoice_id, transaction_id))
    callback_url = (base_url.rstrip("/") +
                    f"/company/checkout/return?session={session_id}")
    try:
        result = provider.create_subscription_checkout(
            given_id=given_id, provider_plan_id=provider_plan_id,
            amount_halalas=amounts["total_halalas"], currency=CURRENCY,
            callback_url=callback_url,
            metadata={"company_id": str(company_id),
                      "checkout_session_id": str(session_id),
                      "plan_code": plan_code,
                      "billing_period": billing_period})
    except PaymentError:
        conn.execute(
            "UPDATE checkout_sessions SET status = 'failed', "
            "updated_at = ? WHERE id = ?", (_now(), session_id))
        conn.execute(
            "UPDATE payment_transactions SET status = 'failed', "
            "failure_reason = 'provider_unavailable_or_not_configured', "
            "updated_at = ? WHERE id = ?", (_now(), transaction_id))
        raise
    provider_status = str(result.get("status") or "initiated").lower()
    if provider_status not in PROVIDER_SUBSCRIPTION_STATUSES:
        provider_status = "initiated"
    conn.execute(
        "UPDATE checkout_sessions SET provider_subscription_id = ?, "
        "checkout_url = ?, provider_status = ?, updated_at = ? "
        "WHERE id = ?",
        (result["provider_subscription_id"], result["checkout_url"],
         provider_status, _now(), session_id))
    conn.execute(
        "UPDATE payment_transactions SET provider_subscription_id = ?, "
        "provider_status = ?, updated_at = ? WHERE id = ?",
        (result["provider_subscription_id"], provider_status, _now(),
         transaction_id))
    # initiated (even with HTTP 201) grants no access by itself.
    sync_provider_status(conn, company_id, provider_status)
    _history(conn, company_id, "checkout_created",
             transaction_id=transaction_id, invoice_id=invoice_id,
             amount_halalas=amounts["total_halalas"],
             provider_reference=result["provider_subscription_id"])
    return {
        "checkout_session_id": session_id,
        "transaction_id": transaction_id,
        "invoice_id": invoice_id,
        "checkout_url": result["checkout_url"],
        "provider_subscription_id": result["provider_subscription_id"],
        "plan_code": plan_code, "billing_period": billing_period,
        "amount_halalas": amounts["total_halalas"],
        "amount_sar": halalas_to_sar(amounts["total_halalas"]),
        "subtotal_sar": halalas_to_sar(amounts["subtotal_halalas"]),
        "tax_sar": halalas_to_sar(amounts["tax_halalas"]),
        "tax_rate_percent": amounts["tax_rate_percent"],
        "currency": CURRENCY, "status": "pending",
        "provider_status": provider_status,
        "methods": enabled_methods(),
        "mada_renewal_note": MADA_RENEWAL_NOTE,
    }


# --- Verification / activation ---------------------------------------

def _activate(conn, tx: dict, payment: dict, *,
              subscription: dict | None = None,
              now: str | None = None):
    """Collect one billing cycle and extend exactly once.

    The cycle row is the idempotency anchor: if it is already
    paid, the current expiry is returned without extending again,
    whatever duplicate webhook/return verification arrived.
    """
    now = now or _now()
    cycle = _ensure_cycle(conn, tx, payment, subscription)
    company = tenancy.company_profile(conn, tx["company_id"])
    if cycle["status"] == "paid":
        return company.get("subscription_expires_at")
    period = tx["billing_period"]
    days = PERIOD_DAYS[period]
    current_expiry = _parse(company.get("subscription_expires_at"))
    now_dt = _parse(now)
    provider_cycle = (subscription or {}).get("latest_cycle") or {}
    provider_end = _parse(provider_cycle.get("period_end")
                          or (subscription or {}).get(
                              "current_period_end"))
    provider_start = _parse(provider_cycle.get("period_start")
                            or (subscription or {}).get(
                                "current_period_start"))
    if provider_end and provider_end > now_dt:
        expires_dt = provider_end
        start_dt = provider_start or now_dt
    else:
        base = current_expiry if (current_expiry
                                  and current_expiry > now_dt
                                  and tx.get("is_renewal")) else now_dt
        start_dt = base
        expires_dt = base + timedelta(days=days)
    expires = expires_dt.isoformat(timespec="seconds")
    period_start = start_dt.isoformat(timespec="seconds")
    method, label = _safe_method_label(payment)
    provider_status = str((subscription or {}).get("status")
                          or "active").lower()
    if provider_status not in PROVIDER_SUBSCRIPTION_STATUSES:
        provider_status = "active"
    internal = "trial" if provider_status == "trialing" else "active"
    conn.execute(
        "UPDATE billing_cycles SET status = 'paid', "
        "transaction_id = ?, invoice_id = ?, period_start = ?, "
        "period_end = ?, collected_at = ?, updated_at = ? WHERE id = ?",
        (tx["id"], tx.get("invoice_id"), period_start, expires, now,
         _now(), cycle["id"]))
    conn.execute(
        "UPDATE companies SET subscription_plan = ?, "
        "subscription_status = ?, subscription_started_at = ?, "
        "subscription_expires_at = ?, next_renewal_at = ?, "
        "grace_until = NULL, auto_renew = 1, "
        "cancel_at_period_end = 0, "
        "provider_subscription_status = ?, "
        "provider_status_updated_at = ?, "
        "moyasar_subscription_id = ?, payment_method_label = ?, "
        "updated_at = ? WHERE id = ?",
        (tx["plan_code"], internal, period_start, expires, expires,
         provider_status, _now(),
         tx.get("provider_subscription_id") or "", label, _now(),
         tx["company_id"]))
    conn.execute(
        "UPDATE payment_transactions SET status = 'paid', "
        "provider_payment_id = ?, payment_method = ?, method_label = ?, "
        "failure_reason = '', paid_at = ?, billing_cycle_id = ?, "
        "cycle_sequence = ?, period_start = ?, period_end = ?, "
        "provider_status = ?, updated_at = ? WHERE id = ?",
        (str(payment.get("id") or ""), method, label, now,
         cycle["provider_cycle_id"], cycle.get("cycle_sequence"),
         period_start, expires, provider_status, _now(), tx["id"]))
    if tx.get("invoice_id"):
        conn.execute(
            "UPDATE invoices SET status = 'paid', payment_method = ?, "
            "payment_reference = ?, paid_at = ?, recorded_by = ?, "
            "period_start = ?, period_end = ?, billing_cycle_id = ?, "
            "updated_at = ? WHERE id = ?",
            (method or "moyasar", str(payment.get("id") or ""), now,
             "payment_system", period_start, expires,
             cycle["provider_cycle_id"], _now(), tx["invoice_id"]))
    if tx.get("checkout_session_id"):
        conn.execute(
            "UPDATE checkout_sessions SET status = 'paid', "
            "provider_status = ?, updated_at = ? WHERE id = ?",
            (provider_status, _now(), tx["checkout_session_id"]))
    tenancy._record_subscription(
        conn, tx["company_id"], plan=tx["plan_code"], status=internal,
        action="renew" if tx.get("is_renewal") else "activate",
        started_at=period_start, expires_at=expires,
        reason="payment_verified", actor="payment_system")
    tenancy.log_admin_action(
        conn, "payment_verified_subscription_activated", "company",
        tx["company_id"],
        {"transaction_id": tx["id"], "plan": tx["plan_code"],
         "period": period, "expires_at": expires,
         "billing_cycle_id": cycle["provider_cycle_id"],
         "cycle_sequence": cycle.get("cycle_sequence")},
        actor="payment_system")
    _history(conn, tx["company_id"],
             "renewal_collected" if tx.get("is_renewal")
             else "payment_collected",
             transaction_id=tx["id"], invoice_id=tx.get("invoice_id"),
             amount_halalas=tx["amount_halalas"],
             provider_reference=str(payment.get("id") or ""))
    _notify(conn, tx["company_id"],
            "renewal_succeeded" if tx.get("is_renewal")
            else "payment_succeeded",
            f"tx-{tx['id']}", tx["id"])
    return expires


def _mark_failed(conn, tx: dict, payment: dict, *,
                 subscription: dict | None = None):
    reason = _safe_failure(payment)
    cycle = _ensure_cycle(conn, tx, payment, subscription)
    if cycle["status"] != "paid":
        conn.execute(
            "UPDATE billing_cycles SET status = 'failed', "
            "transaction_id = ?, updated_at = ? WHERE id = ?",
            (tx["id"], _now(), cycle["id"]))
    provider_status = str((subscription or {}).get("status") or "").lower()
    if provider_status not in PROVIDER_SUBSCRIPTION_STATUSES:
        # Renewal failure => past_due; first-signup decline stays
        # initiated. Neither is treated as paid.
        provider_status = "past_due" if tx.get("is_renewal") else "initiated"
    conn.execute(
        "UPDATE payment_transactions SET status = 'failed', "
        "provider_payment_id = ?, failure_reason = ?, "
        "billing_cycle_id = ?, cycle_sequence = ?, "
        "provider_status = ?, updated_at = ? WHERE id = ?",
        (str(payment.get("id") or ""), reason,
         cycle["provider_cycle_id"], cycle.get("cycle_sequence"),
         provider_status, _now(), tx["id"]))
    if tx.get("checkout_session_id"):
        conn.execute(
            "UPDATE checkout_sessions SET status = 'failed', "
            "provider_status = ?, updated_at = ? WHERE id = ?",
            (provider_status, _now(), tx["checkout_session_id"]))
    # Grace period only when the admin approved its duration.
    settings = get_settings(conn)
    company = tenancy.company_profile(conn, tx["company_id"])
    if settings["grace_days"] and provider_status == "past_due":
        base = company.get("subscription_expires_at") or _now()
        if str(base) < _now():
            base = _now()
        grace_until = _add_days(base, settings["grace_days"])
        conn.execute(
            "UPDATE companies SET grace_until = ?, updated_at = ? "
            "WHERE id = ?", (grace_until, _now(), tx["company_id"]))
    sync_provider_status(conn, tx["company_id"], provider_status,
                         subscription=subscription)
    _history(conn, tx["company_id"],
             "renewal_failed" if tx.get("is_renewal")
             else "payment_failed",
             transaction_id=tx["id"], invoice_id=tx.get("invoice_id"),
             amount_halalas=tx["amount_halalas"],
             provider_reference=str(payment.get("id") or ""),
             reason=reason)
    _notify(conn, tx["company_id"],
            "renewal_failed" if tx.get("is_renewal") else "payment_failed",
            f"tx-{tx['id']}", tx["id"])
    tenancy.log_admin_action(
        conn, "payment_failed", "company", tx["company_id"],
        {"transaction_id": tx["id"], "reason": reason,
         "provider_status": provider_status},
        actor="payment_system")
    return reason


def _verify_amount_currency(tx: dict, payment: dict) -> bool:
    try:
        amount = int(payment.get("amount"))
    except (TypeError, ValueError):
        return False
    return (amount == int(tx["amount_halalas"])
            and str(payment.get("currency") or "").upper() == CURRENCY)


def _company_linkage_ok(tx: dict, payment: dict) -> bool:
    metadata = payment.get("metadata") or {}
    claimed = metadata.get("company_id")
    return claimed in (None, "", str(tx["company_id"]), tx["company_id"])


def _subscription_payment_match(tx: dict, payment: dict,
                                subscription: dict | None) -> bool:
    """Subscription, payment and billing cycle must agree."""
    tx_sub = str(tx.get("provider_subscription_id") or "")
    pay_sub = str(payment.get("subscription_id") or "")
    if tx_sub and pay_sub and tx_sub != pay_sub:
        return False
    if subscription:
        sub_id = str(subscription.get("id") or "")
        if tx_sub and sub_id and tx_sub != sub_id:
            return False
        cycle = subscription.get("latest_cycle") or {}
        cycle_payment = str(cycle.get("payment_id") or "")
        # Only enforce when the payment claims this cycle; a late
        # event for an older cycle is handled by cycle identity.
        payment_cycle = str(payment.get("billing_cycle_id")
                            or payment.get("cycle_id") or "")
        if cycle_payment and payment_cycle and \
                str(cycle.get("id") or "") == payment_cycle and \
                cycle_payment != str(payment.get("id") or ""):
            return False
        metadata = subscription.get("metadata") or {}
        claimed = metadata.get("company_id")
        if claimed not in (None, "", str(tx["company_id"]),
                           tx["company_id"]):
            return False
    return True


def process_verified_payment(conn, tx: dict, payment: dict, *,
                             subscription: dict | None = None,
                             event_created_at: str | None = None) -> dict:
    """Apply a server-fetched payment to a transaction. Idempotent:
    a paid cycle never extends twice, a paid transaction never
    regresses, and an old failed event cannot cancel a newer
    paid subscription. Extension only after the specific billing
    cycle is verified collected."""
    status = str(payment.get("status") or "").lower()
    if not _verify_amount_currency(tx, payment):
        return {"result": "rejected_amount_or_currency"}
    if not _company_linkage_ok(tx, payment):
        return {"result": "rejected_company_mismatch"}
    if not _subscription_payment_match(tx, payment, subscription):
        return {"result": "rejected_subscription_payment_mismatch"}
    if tx["status"] in ("paid", "partially_refunded", "refunded"):
        if status != "paid":
            return {"result": "ignored_old_event"}
        if str(payment.get("id") or "") == (tx.get("provider_payment_id")
                                            or ""):
            return {"result": "already_processed"}
        # A different paid payment on the same subscription = renewal.
        return _process_renewal_payment(conn, tx, payment,
                                        subscription=subscription)
    if status == "paid":
        cycle = _ensure_cycle(conn, tx, payment, subscription)
        if cycle["status"] == "paid":
            return {"result": "already_processed"}
        expires = _activate(conn, tx, payment,
                            subscription=subscription)
        return {"result": "renewed" if tx.get("is_renewal")
                else "activated", "expires_at": expires}
    if status == "failed":
        event_dt = _parse(event_created_at)
        paid_tx = conn.execute(
            "SELECT paid_at FROM payment_transactions WHERE company_id = ? "
            "AND status = 'paid' ORDER BY id DESC LIMIT 1",
            (tx["company_id"],)).fetchone()
        if event_dt and paid_tx and _parse(dict(paid_tx)["paid_at"]) \
                and _parse(dict(paid_tx)["paid_at"]) > event_dt:
            return {"result": "ignored_old_event"}
        reason = _mark_failed(conn, tx, payment,
                              subscription=subscription)
        return {"result": "renewal_failed" if tx.get("is_renewal")
                else "failed", "reason": reason}
    return {"result": "pending"}


def _process_renewal_payment(conn, previous_tx: dict, payment: dict, *,
                             subscription: dict | None = None) -> dict:
    if not _company_linkage_ok(previous_tx, payment):
        return {"result": "rejected_company_mismatch"}
    if not _subscription_payment_match(previous_tx, payment,
                                       subscription):
        return {"result": "rejected_subscription_payment_mismatch"}
    payment_id = str(payment.get("id") or "")
    existing = _row(conn,
                    "SELECT * FROM payment_transactions "
                    "WHERE provider_payment_id = ?", (payment_id,))
    if existing and existing["status"] in (
            "paid", "partially_refunded", "refunded"):
        return {"result": "already_processed"}
    # Same billing cycle already recorded: reuse its transaction
    # and invoice (recovery after failure), never duplicate.
    cycle_id, _sequence = _cycle_identity(previous_tx, payment,
                                          subscription)
    sub_id = str(previous_tx.get("provider_subscription_id")
                 or payment.get("subscription_id") or "")
    cycle = _row(conn,
                 "SELECT * FROM billing_cycles WHERE "
                 "provider_subscription_id = ? AND provider_cycle_id = ?",
                 (sub_id, cycle_id))
    if cycle and cycle["status"] == "paid":
        return {"result": "already_processed"}
    if existing is not None:
        tx = existing
    elif cycle and cycle.get("transaction_id"):
        tx = _row(conn, "SELECT * FROM payment_transactions WHERE id = ?",
                  (cycle["transaction_id"],))
    else:
        tx = None
    if tx is not None:
        if not _verify_amount_currency(tx, payment):
            return {"result": "rejected_amount_or_currency"}
        if str(payment.get("status") or "").lower() == "paid":
            expires = _activate(conn, tx, payment,
                                subscription=subscription)
            return {"result": "renewed", "expires_at": expires,
                    "transaction_id": tx["id"]}
        reason = _mark_failed(conn, tx, payment,
                              subscription=subscription)
        return {"result": "renewal_failed", "reason": reason,
                "transaction_id": tx["id"]}
    company = tenancy.company_profile(conn, previous_tx["company_id"])
    plan = tenancy.get_subscription_plan(conn, previous_tx["plan_code"])
    price = (plan.get("price_monthly_sar")
             if previous_tx["billing_period"] == "monthly"
             else plan.get("price_annual_sar")) if plan else None
    amounts = compute_amounts(conn, float(price)) if price else {
        "subtotal_halalas": previous_tx["amount_halalas"],
        "tax_halalas": 0, "tax_rate_percent": None,
        "total_halalas": previous_tx["amount_halalas"],
        "seller_name": "", "seller_tax_number": ""}
    cur = conn.execute(
        "INSERT INTO payment_transactions (company_id, plan_code, "
        "billing_period, amount_halalas, currency, status, "
        "provider_subscription_id, is_renewal, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, 'pending', ?, 1, ?, ?)",
        (previous_tx["company_id"], previous_tx["plan_code"],
         previous_tx["billing_period"], amounts["total_halalas"], CURRENCY,
         sub_id, _now(), _now()))
    tx_id = cur.lastrowid
    invoice_id = _create_invoice_for(
        conn, company=company, plan_code=previous_tx["plan_code"],
        period=previous_tx["billing_period"], amounts=amounts,
        transaction_id=tx_id)
    conn.execute(
        "UPDATE payment_transactions SET invoice_id = ? WHERE id = ?",
        (invoice_id, tx_id))
    tx = _row(conn, "SELECT * FROM payment_transactions WHERE id = ?",
              (tx_id,))
    if str(payment.get("status") or "").lower() == "paid":
        if not _verify_amount_currency(tx, payment):
            return {"result": "rejected_amount_or_currency"}
        expires = _activate(conn, tx, payment,
                            subscription=subscription)
        return {"result": "renewed", "expires_at": expires,
                "transaction_id": tx_id}
    reason = _mark_failed(conn, tx, payment, subscription=subscription)
    return {"result": "renewal_failed", "reason": reason,
            "transaction_id": tx_id}


def verify_checkout_session(conn, company_id: int, session_id: int,
                            provider) -> dict:
    """Return-page verification: re-fetch from the provider server-
    side. The browser return itself (or HTTP 201 at creation)
    never activates anything; only a collected cycle does."""
    session = _row(conn,
                   "SELECT * FROM checkout_sessions WHERE id = ? "
                   "AND company_id = ?", (session_id, company_id))
    if session is None:
        raise PaymentError("session_not_found")
    tx = _row(conn, "SELECT * FROM payment_transactions WHERE id = ?",
              (session["transaction_id"],))
    if tx["status"] == "paid":
        return {"result": "already_processed", "status": "paid"}
    subscription = provider.fetch_subscription(
        session["provider_subscription_id"])
    payment = subscription.get("payment") or {}
    if not payment.get("id") and subscription.get("payment_id"):
        payment = provider.fetch_payment(subscription["payment_id"])
    cycle = subscription.get("latest_cycle") or {}
    if str(payment.get("status") or "").lower() != "paid" and \
            str(cycle.get("status") or "").lower() == "paid" and \
            str(cycle.get("payment_id") or "") == \
            str(payment.get("id") or ""):
        # The specific cycle is collected: that is the evidence.
        payment = {**payment, "status": "paid",
                   "amount": cycle.get("amount", tx["amount_halalas"]),
                   "currency": cycle.get("currency", CURRENCY)}
    provider_status = str(subscription.get("status") or "").lower()
    if str(payment.get("status") or "").lower() not in ("paid", "failed"):
        if provider_status in PROVIDER_SUBSCRIPTION_STATUSES:
            sync_provider_status(conn, company_id, provider_status,
                                 subscription=subscription)
        return {"result": "pending", "status": tx["status"],
                "provider_status": provider_status,
                "transaction_id": tx["id"]}
    outcome = process_verified_payment(conn, tx, payment,
                                       subscription=subscription)
    fresh = _row(conn, "SELECT * FROM payment_transactions WHERE id = ?",
                 (tx["id"],))
    return {**outcome, "status": fresh["status"],
            "provider_status": provider_status,
            "transaction_id": tx["id"]}


# --- Webhook ----------------------------------------------------------

def handle_webhook(conn, payload: dict, provider, *,
                   expected_secret: str | None = None) -> dict:
    """Moyasar webhook: constant-time secret_token check, server
    re-fetch of BOTH subscription and payment, amount/currency/
    company/subscription/cycle matching, idempotency, and
    out-of-order protection. No secrets/card data are logged.
    Native provider statuses sync separately from internal status.
    """
    secret = webhook_secret() if expected_secret is None else expected_secret
    provided = str(payload.get("secret_token") or "")
    if not secret or not provided or not hmac.compare_digest(provided, secret):
        raise PaymentError("webhook_unauthorized")
    event_type = str(payload.get("type") or "")
    data = payload.get("data") or {}
    event_id = str(payload.get("id") or
                   f"{event_type}:{data.get('id') or ''}")
    if not event_id.strip(":"):
        raise PaymentError("webhook_invalid")
    payload_hash = hashlib.sha256(
        json.dumps({k: v for k, v in payload.items()
                    if k != "secret_token"},
                   sort_keys=True, default=str).encode()).hexdigest()
    existing = _row(conn,
                    "SELECT * FROM webhook_events WHERE provider = ? "
                    "AND event_id = ?", (PROVIDER_NAME, event_id))
    if existing and existing["status"] == "processed":
        return {"result": "already_processed", "event_id": event_id}
    provider_payment_id = str(data.get("id") or "") \
        if event_type.startswith("payment") else ""
    provider_subscription_id = str(
        data.get("subscription_id") or
        (data.get("id") if event_type.startswith("subscription") else "")
        or "")
    event_created_at = payload.get("created_at") or data.get("created_at")
    if existing is None:
        conn.execute(
            "INSERT INTO webhook_events (provider, event_id, event_type, "
            "provider_payment_id, provider_subscription_id, payload_hash, "
            "status, event_created_at, received_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'received', ?, ?)",
            (PROVIDER_NAME, event_id, event_type, provider_payment_id,
             provider_subscription_id, payload_hash,
             event_created_at, _now()))

    def finish(status, reason):
        conn.execute(
            "UPDATE webhook_events SET status = ?, reason = ?, "
            "processed_at = ? WHERE provider = ? AND event_id = ?",
            (status, reason[:200], _now(), PROVIDER_NAME, event_id))
        return {"result": reason, "event_id": event_id}

    # Locate the transaction without trusting payload amounts.
    tx = None
    if provider_payment_id:
        tx = _row(conn,
                  "SELECT * FROM payment_transactions "
                  "WHERE provider_payment_id = ?", (provider_payment_id,))
    if tx is None and provider_subscription_id:
        tx = _row(conn,
                  "SELECT * FROM payment_transactions "
                  "WHERE provider_subscription_id = ? "
                  "ORDER BY id DESC LIMIT 1", (provider_subscription_id,))
    metadata = data.get("metadata") or {}
    if tx is None and metadata.get("checkout_session_id"):
        try:
            session_id = int(metadata["checkout_session_id"])
        except (TypeError, ValueError):
            session_id = None
        if session_id:
            session = _row(conn,
                           "SELECT * FROM checkout_sessions WHERE id = ?",
                           (session_id,))
            if session:
                tx = _row(conn,
                          "SELECT * FROM payment_transactions WHERE id = ?",
                          (session["transaction_id"],))
    if tx is None:
        # Subscription-only event for a known company subscription.
        company = None
        if provider_subscription_id:
            company = _row(
                conn,
                "SELECT * FROM companies WHERE "
                "moyasar_subscription_id = ?",
                (provider_subscription_id,))
        if company is None:
            return finish("ignored", "unknown_transaction")
        tx = {"id": None, "company_id": company["id"],
              "provider_subscription_id": provider_subscription_id,
              "status": "", "amount_halalas": 0,
              "billing_period": "monthly", "plan_code": "",
              "is_renewal": 1, "invoice_id": None,
              "checkout_session_id": None, "provider_payment_id": ""}
    # Out-of-order protection: an old failure event must never
    # cancel a newer paid subscription.
    event_dt = _parse(event_created_at)
    if event_dt and tx.get("paid_at") and _parse(tx["paid_at"]) \
            and event_dt < _parse(tx["paid_at"]) \
            and "fail" in event_type:
        return finish("processed", "ignored_old_event")
    # Re-fetch subscription AND payment server-side; payload
    # status/amount are never trusted.
    subscription = None
    payment = {}
    try:
        sub_id = provider_subscription_id or \
            tx.get("provider_subscription_id") or ""
        if sub_id:
            subscription = provider.fetch_subscription(sub_id)
        if provider_payment_id:
            payment = provider.fetch_payment(provider_payment_id)
        elif subscription:
            payment = subscription.get("payment") or {}
            if not payment.get("id") and subscription.get("payment_id"):
                payment = provider.fetch_payment(subscription["payment_id"])
    except PaymentError:
        conn.execute(
            "UPDATE webhook_events SET status = 'retryable', "
            "reason = 'provider_unavailable' WHERE provider = ? "
            "AND event_id = ?", (PROVIDER_NAME, event_id))
        raise
    provider_status = str((subscription or {}).get("status")
                          or "").lower()
    # Event-type hint only when it names a native status and the
    # fetched subscription agrees or is unavailable.
    hinted = event_type.removeprefix("subscription_")
    if hinted == "cancelled":
        hinted = "canceled"
    if hinted in PROVIDER_SUBSCRIPTION_STATUSES and \
            provider_status in ("", hinted):
        provider_status = hinted
    cycle = (subscription or {}).get("latest_cycle") or {}
    cycle_collected = str(cycle.get("status") or "").lower() == "paid" \
        and str(cycle.get("payment_id") or "") == \
        str(payment.get("id") or "")
    if cycle_collected and \
            str(payment.get("status") or "").lower() != "paid":
        payment = {**payment, "status": "paid",
                   "amount": cycle.get("amount", tx["amount_halalas"]),
                   "currency": cycle.get("currency", CURRENCY)}
    payment_status = str(payment.get("status") or "").lower()
    # Subscription status events without a collectible payment:
    # sync native/internal status only, grant nothing new.
    if event_type.startswith("subscription") and \
            payment_status not in ("paid", "failed"):
        if provider_status in PROVIDER_SUBSCRIPTION_STATUSES:
            outcome = sync_provider_status(
                conn, tx["company_id"], provider_status,
                subscription=subscription,
                cycle_collected=cycle_collected,
                event_created_at=event_created_at)
            return finish("processed", outcome["result"]
                          if outcome["result"] != "synced"
                          else f"provider_status_{provider_status}")
        return finish("processed", "pending")
    if tx.get("id") is None:
        return finish("ignored", "unknown_transaction")
    # Renewal: a new payment id on a known subscription, or a
    # recovery payment for an unpaid cycle.
    if provider_payment_id and tx["status"] in (
            "paid", "partially_refunded", "refunded") and \
            provider_payment_id != (tx.get("provider_payment_id") or ""):
        outcome = _process_renewal_payment(
            conn, tx, payment, subscription=subscription)
    elif event_type.startswith("subscription") and \
            provider_status == "past_due" and \
            tx["status"] in ("paid", "partially_refunded", "refunded"):
        outcome = _process_renewal_payment(
            conn, tx, payment, subscription=subscription)
    else:
        outcome = process_verified_payment(
            conn, tx, payment, subscription=subscription,
            event_created_at=event_created_at)
    # Keep native status in sync for status-bearing events that
    # did not already set it (activation/failure set it above).
    if provider_status in PROVIDER_SUBSCRIPTION_STATUSES and \
            outcome["result"] in ("pending", "already_processed",
                                  "ignored_old_event"):
        sync_provider_status(
            conn, tx["company_id"], provider_status,
            subscription=subscription,
            cycle_collected=cycle_collected,
            event_created_at=event_created_at)
    return finish("processed", outcome["result"])


def cancel_renewal(conn, company_id: int, provider, *,
                   actor: str = "company") -> dict:
    """Cancel auto-renewal; access remains until the paid period
    ends. Provider status becomes canceled, internal status stays
    active/trial until expiry, then routing eligibility ends."""
    company = tenancy.company_profile(conn, company_id)
    if company is None:
        raise PaymentError("company_not_found")
    sub_id = str(company.get("moyasar_subscription_id") or "")
    if not sub_id:
        raise PaymentError("no_provider_subscription")
    result = provider.cancel_subscription(sub_id)
    provider_status = str(result.get("status") or "canceled").lower()
    if provider_status not in PROVIDER_SUBSCRIPTION_STATUSES:
        provider_status = "canceled"
    sync_provider_status(conn, company_id, provider_status, actor=actor)
    _history(conn, company_id, "renewal_canceled",
             provider_reference=sub_id, actor=actor,
             reason=f"access_until={company.get('subscription_expires_at')}")
    _notify(conn, company_id, "renewal_canceled",
            f"cancel-{sub_id}")
    fresh = tenancy.company_profile(conn, company_id)
    return {"result": "renewal_canceled",
            "provider_status": provider_status,
            "internal_status": fresh.get("subscription_status"),
            "access_until": fresh.get("subscription_expires_at"),
            "cancel_at_period_end": True, "auto_renew": False}


# --- Refunds ----------------------------------------------------------

def request_refund(conn, company_id: int, transaction_id: int, *,
                   amount_halalas: int | None = None,
                   reason: str = "") -> dict:
    tx = _row(conn,
              "SELECT * FROM payment_transactions WHERE id = ? "
              "AND company_id = ?", (transaction_id, company_id))
    if tx is None:
        raise PaymentError("transaction_not_found")
    if tx["status"] not in ("paid", "partially_refunded"):
        raise PaymentError("refund_not_allowed",
                           "Only a paid transaction can be refunded.")
    remaining = int(tx["amount_halalas"]) - int(tx["refunded_halalas"] or 0)
    amount = int(amount_halalas) if amount_halalas else remaining
    if amount <= 0 or amount > remaining:
        raise PaymentError("invalid_refund_amount")
    pending = _row(conn,
                   "SELECT id FROM refund_requests WHERE transaction_id = ? "
                   "AND status = 'requested'", (transaction_id,))
    if pending:
        raise PaymentError("refund_already_requested")
    cur = conn.execute(
        "INSERT INTO refund_requests (company_id, transaction_id, "
        "invoice_id, amount_halalas, reason, status, created_at, "
        "updated_at) VALUES (?, ?, ?, ?, ?, 'requested', ?, ?)",
        (company_id, transaction_id, tx.get("invoice_id"), amount,
         str(reason or "")[:500], _now(), _now()))
    refund_id = cur.lastrowid
    _history(conn, company_id, "refund_requested",
             transaction_id=transaction_id,
             invoice_id=tx.get("invoice_id"), amount_halalas=amount,
             actor="company", reason=reason)
    _notify(conn, company_id, "refund_requested", f"refund-{refund_id}")
    return _row(conn, "SELECT * FROM refund_requests WHERE id = ?",
                (refund_id,))


def review_refund(conn, refund_id: int, *, approve: bool, actor: str,
                  reason: str = "", provider=None) -> dict:
    """Admin review; execution via the provider only after approval.
    Companies can never execute their own refund."""
    refund = _row(conn, "SELECT * FROM refund_requests WHERE id = ?",
                  (refund_id,))
    if refund is None:
        raise PaymentError("refund_not_found")
    if refund["status"] != "requested":
        raise PaymentError("refund_already_reviewed")
    if not approve:
        conn.execute(
            "UPDATE refund_requests SET status = 'rejected', "
            "reviewed_by = ?, reviewed_at = ?, review_reason = ?, "
            "updated_at = ? WHERE id = ?",
            (actor, _now(), str(reason or "")[:500], _now(), refund_id))
        tenancy.log_admin_action(conn, "refund_rejected", "refund",
                                 refund_id, {"reason": reason}, actor=actor)
        _history(conn, refund["company_id"], "refund_rejected",
                 transaction_id=refund["transaction_id"],
                 invoice_id=refund.get("invoice_id"),
                 amount_halalas=refund["amount_halalas"],
                 actor=actor, reason=reason)
        _notify(conn, refund["company_id"], "refund_rejected",
                f"refund-{refund_id}")
        return _row(conn, "SELECT * FROM refund_requests WHERE id = ?",
                    (refund_id,))
    if refund.get("provider_refund_id") or \
            refund["status"] == "executed":
        raise PaymentError("refund_already_executed")
    tx = _row(conn, "SELECT * FROM payment_transactions WHERE id = ?",
              (refund["transaction_id"],))
    remaining = int(tx["amount_halalas"]) - int(tx["refunded_halalas"] or 0)
    if int(refund["amount_halalas"]) > remaining:
        raise PaymentError("invalid_refund_amount")
    if provider is None:
        provider = default_provider()
    try:
        result = provider.refund(tx["provider_payment_id"],
                                 int(refund["amount_halalas"]), reason)
    except PaymentError:
        conn.execute(
            "UPDATE refund_requests SET status = 'failed', "
            "reviewed_by = ?, reviewed_at = ?, review_reason = ?, "
            "updated_at = ? WHERE id = ?",
            (actor, _now(), str(reason or "")[:500], _now(), refund_id))
        raise
    refunded_total = int(tx["refunded_halalas"] or 0) + \
        int(refund["amount_halalas"])
    full = refunded_total >= int(tx["amount_halalas"])
    conn.execute(
        "UPDATE refund_requests SET status = 'executed', reviewed_by = ?, "
        "reviewed_at = ?, review_reason = ?, provider_refund_id = ?, "
        "executed_at = ?, updated_at = ? WHERE id = ?",
        (actor, _now(), str(reason or "")[:500],
         str(result.get("id") or ""), _now(), _now(), refund_id))
    conn.execute(
        "UPDATE payment_transactions SET refunded_halalas = ?, "
        "status = ?, updated_at = ? WHERE id = ?",
        (refunded_total, "refunded" if full else "partially_refunded",
         _now(), tx["id"]))
    if tx.get("invoice_id"):
        conn.execute(
            "UPDATE invoices SET status = ?, refunded_amount = ?, "
            "updated_at = ? WHERE id = ?",
            ("refunded" if full else "partially_refunded",
             halalas_to_sar(refunded_total), _now(), tx["invoice_id"]))
    tenancy.log_admin_action(
        conn, "refund_executed", "refund", refund_id,
        {"amount_halalas": refund["amount_halalas"],
         "provider_refund_id": str(result.get("id") or ""),
         "reason": reason}, actor=actor)
    # A refund never reactivates or extends a subscription by
    # itself; any access change is a separate explicit decision.
    _history(conn, refund["company_id"],
             "refund_executed_full" if full else "refund_executed_partial",
             transaction_id=tx["id"], invoice_id=tx.get("invoice_id"),
             amount_halalas=refund["amount_halalas"],
             provider_reference=str(result.get("id") or ""),
             actor=actor, reason=reason)
    _notify(conn, refund["company_id"], "refund_executed",
            f"refund-{refund_id}", tx["id"])
    return _row(conn, "SELECT * FROM refund_requests WHERE id = ?",
                (refund_id,))


# --- Views / stats ----------------------------------------------------

def company_billing_view(conn, company_id: int) -> dict | None:
    view = tenancy.company_subscription_view(conn, company_id)
    if view is None:
        return None
    company = tenancy.company_profile(conn, company_id)
    txs = [dict(r) for r in conn.execute(
        "SELECT * FROM payment_transactions WHERE company_id = ? "
        "ORDER BY id DESC", (company_id,)).fetchall()]
    refunds = [dict(r) for r in conn.execute(
        "SELECT * FROM refund_requests WHERE company_id = ? "
        "ORDER BY id DESC", (company_id,)).fetchall()]
    notifications = [dict(r) for r in conn.execute(
        "SELECT * FROM company_payment_notifications "
        "WHERE company_id = ? ORDER BY id DESC LIMIT 50",
        (company_id,)).fetchall()]
    settings = get_settings(conn)
    cycles = [dict(r) for r in conn.execute(
        "SELECT * FROM billing_cycles WHERE company_id = ? "
        "ORDER BY id DESC", (company_id,)).fetchall()]
    history = [dict(r) for r in conn.execute(
        "SELECT * FROM payment_history_events WHERE company_id = ? "
        "ORDER BY id DESC LIMIT 100", (company_id,)).fetchall()]
    view.update({
        "provider_subscription_status": company.get(
            "provider_subscription_status") or "",
        "provider_eligibility": tenancy.PROVIDER_ELIGIBILITY,
        "cancel_at_period_end": bool(company.get("cancel_at_period_end")),
        "billing_cycles": cycles,
        "payment_history": history,
        "mada_renewal_note": MADA_RENEWAL_NOTE,
        "next_renewal_at": company.get("next_renewal_at"),
        "grace_until": company.get("grace_until"),
        "auto_renew": bool(company.get("auto_renew")),
        "payment_method_label": company.get("payment_method_label") or "",
        "available_plans": available_plans(conn),
        "enabled_methods": enabled_methods(),
        "method_labels": {m: METHOD_LABELS[m] for m in enabled_methods()},
        "transactions": txs,
        "refund_requests": refunds,
        "payment_notifications": notifications,
        "terms_version": settings["terms_version"],
        "currency": CURRENCY,
        "customers_free": True,
        "company_subscription_only": True,
    })
    return view


def admin_payments(conn) -> dict:
    txs = [dict(r) for r in conn.execute(
        "SELECT t.*, c.name AS company_name FROM payment_transactions t "
        "JOIN companies c ON c.id = t.company_id ORDER BY t.id DESC"
    ).fetchall()]
    refunds = [dict(r) for r in conn.execute(
        "SELECT r.*, c.name AS company_name FROM refund_requests r "
        "JOIN companies c ON c.id = r.company_id ORDER BY r.id DESC"
    ).fetchall()]

    def total(rows, key="amount_halalas"):
        return halalas_to_sar(sum(int(r[key] or 0) for r in rows))

    successful = [t for t in txs
                  if t["status"] in ("paid", "partially_refunded", "refunded")]
    failed = [t for t in txs if t["status"] == "failed"]
    pending = [t for t in txs if t["status"] == "pending"]
    renewals = [t for t in txs if t["is_renewal"]]
    subscriptions = tenancy.admin_subscriptions(conn)
    return {
        "transactions": txs,
        "refund_requests": refunds,
        "invoices": tenancy.list_invoices(conn),
        "settings": get_settings(conn),
        "enabled_methods": enabled_methods(),
        "mada_renewal_note": MADA_RENEWAL_NOTE,
        "provider_eligibility": tenancy.PROVIDER_ELIGIBILITY,
        "billing_cycles": [dict(r) for r in conn.execute(
            "SELECT * FROM billing_cycles ORDER BY id DESC").fetchall()],
        "payment_history": [dict(r) for r in conn.execute(
            "SELECT * FROM payment_history_events "
            "ORDER BY id DESC LIMIT 200").fetchall()],
        "provider_plan_versions": tenancy.provider_plan_versions(conn),
        "provider": PROVIDER_NAME,
        "environment": moyasar_env(),
        "stats": {
            # Collected = successful payments only; unpaid invoices
            # are never counted as revenue. Refunds shown separately.
            "successful_total_sar": total(successful),
            "successful_count": len(successful),
            "failed_count": len(failed),
            "pending_count": len(pending),
            "pending_total_sar": total(pending),
            "refunded_total_sar": halalas_to_sar(
                sum(int(t["refunded_halalas"] or 0) for t in txs)),
            "active_subscriptions": sum(
                1 for c in subscriptions["companies"]
                if c["subscription_status"] == "active"),
            "renewals_succeeded": sum(
                1 for t in renewals if t["status"] in
                ("paid", "partially_refunded", "refunded")),
            "renewals_failed": sum(
                1 for t in renewals if t["status"] == "failed"),
            "expiring_soon": subscriptions["expiring_soon"],
            "expired": subscriptions["expired"],
            "failed_renewals": [t for t in renewals
                                if t["status"] == "failed"],
        },
    }


def check_expiring_subscriptions(conn, *, within_days: int = 7) -> int:
    """In-platform expiry notifications (no paid service)."""
    now = datetime.now(timezone.utc)
    created = 0
    rows = conn.execute(
        "SELECT id, subscription_expires_at FROM companies "
        "WHERE subscription_status IN ('active', 'trial') "
        "AND subscription_expires_at IS NOT NULL").fetchall()
    for row in rows:
        company = dict(row)
        expires = _parse(company["subscription_expires_at"])
        if expires and now <= expires <= now + timedelta(days=within_days):
            before = conn.execute(
                "SELECT COUNT(*) AS n FROM company_payment_notifications"
            ).fetchone()
            _notify(conn, company["id"], "subscription_expiring_soon",
                    expires.date().isoformat())
            after = conn.execute(
                "SELECT COUNT(*) AS n FROM company_payment_notifications"
            ).fetchone()
            created += int(dict(after)["n"]) - int(dict(before)["n"])
    return created


def invoice_detail(conn, invoice_id: int, *,
                   company_id: int | None = None) -> dict | None:
    query = ("SELECT i.*, c.name AS company_name, c.email AS company_email, "
             "c.phone AS company_phone FROM invoices i "
             "JOIN companies c ON c.id = i.company_id WHERE i.id = ?")
    params = [invoice_id]
    if company_id is not None:
        query += " AND i.company_id = ?"
        params.append(company_id)
    row = conn.execute(query, params).fetchone()
    if row is None:
        return None
    invoice = tenancy._invoice_view(row)
    invoice["is_tax_invoice"] = False
    invoice["zatca_claim"] = "not_claimed"
    return invoice


# --- Invoice PDF (embedded subset fonts, Arabic shaping/RTL) -------
# Plain invoice document only -- never described as a ZATCA tax
# invoice unless separately configured and approved.

_FONT_FILES = {
    "latin": ("NotoSans-Subset.ttf", "NotoSans", "CIDFontType2"),
    "arabic": ("NotoSansArabic-Subset.ttf", "NotoSansArabic",
               "CIDFontType2"),
    "cjk": ("NotoSansCJK-Subset.ttf", "NotoSansCJKsc", "CIDFontType0"),
}
_font_cache: dict = {}

# Arabic presentation forms: codepoint -> (isolated, final, initial,
# medial); None where the form does not exist.
_ARABIC_FORMS = {
    0x0621: (0xFE80, None, None, None),
    0x0622: (0xFE81, 0xFE82, None, None),
    0x0623: (0xFE83, 0xFE84, None, None),
    0x0624: (0xFE85, 0xFE86, None, None),
    0x0625: (0xFE87, 0xFE88, None, None),
    0x0626: (0xFE89, 0xFE8A, 0xFE8B, 0xFE8C),
    0x0627: (0xFE8D, 0xFE8E, None, None),
    0x0628: (0xFE8F, 0xFE90, 0xFE91, 0xFE92),
    0x0629: (0xFE93, 0xFE94, None, None),
    0x062A: (0xFE95, 0xFE96, 0xFE97, 0xFE98),
    0x062B: (0xFE99, 0xFE9A, 0xFE9B, 0xFE9C),
    0x062C: (0xFE9D, 0xFE9E, 0xFE9F, 0xFEA0),
    0x062D: (0xFEA1, 0xFEA2, 0xFEA3, 0xFEA4),
    0x062E: (0xFEA5, 0xFEA6, 0xFEA7, 0xFEA8),
    0x062F: (0xFEA9, 0xFEAA, None, None),
    0x0630: (0xFEAB, 0xFEAC, None, None),
    0x0631: (0xFEAD, 0xFEAE, None, None),
    0x0632: (0xFEAF, 0xFEB0, None, None),
    0x0633: (0xFEB1, 0xFEB2, 0xFEB3, 0xFEB4),
    0x0634: (0xFEB5, 0xFEB6, 0xFEB7, 0xFEB8),
    0x0635: (0xFEB9, 0xFEBA, 0xFEBB, 0xFEBC),
    0x0636: (0xFEBD, 0xFEBE, 0xFEBF, 0xFEC0),
    0x0637: (0xFEC1, 0xFEC2, 0xFEC3, 0xFEC4),
    0x0638: (0xFEC5, 0xFEC6, 0xFEC7, 0xFEC8),
    0x0639: (0xFEC9, 0xFECA, 0xFECB, 0xFECC),
    0x063A: (0xFECD, 0xFECE, 0xFECF, 0xFED0),
    0x0641: (0xFED1, 0xFED2, 0xFED3, 0xFED4),
    0x0642: (0xFED5, 0xFED6, 0xFED7, 0xFED8),
    0x0643: (0xFED9, 0xFEDA, 0xFEDB, 0xFEDC),
    0x0644: (0xFEDD, 0xFEDE, 0xFEDF, 0xFEE0),
    0x0645: (0xFEE1, 0xFEE2, 0xFEE3, 0xFEE4),
    0x0646: (0xFEE5, 0xFEE6, 0xFEE7, 0xFEE8),
    0x0647: (0xFEE9, 0xFEEA, 0xFEEB, 0xFEEC),
    0x0648: (0xFEED, 0xFEEE, None, None),
    0x0649: (0xFEEF, 0xFEF0, None, None),
    0x064A: (0xFEF1, 0xFEF2, 0xFEF3, 0xFEF4),
}
_LAM_ALEF = {0x0622: (0xFEF5, 0xFEF6), 0x0623: (0xFEF7, 0xFEF8),
             0x0625: (0xFEF9, 0xFEFA), 0x0627: (0xFEFB, 0xFEFC)}
_RIGHT_JOINING = {0x0622, 0x0623, 0x0624, 0x0625, 0x0627, 0x0629,
                  0x062F, 0x0630, 0x0631, 0x0632, 0x0648, 0x0649}


def _is_arabic_char(ch: str) -> bool:
    return "\u0600" <= ch <= "\u06ff" or "\ufb50" <= ch <= "\ufeff"


def _shape_arabic(text: str) -> list[tuple[int, str]]:
    """Shape one Arabic run -> [(presentation codepoint, original)]
    in logical order. Handles joining forms and lam-alef."""
    chars = list(text)
    out: list[tuple[int, str]] = []
    i = 0

    def joins_prev(idx):
        # Previous letter connects forward (dual-joining or tatweel),
        # skipping transparent diacritics.
        j = idx - 1
        while j >= 0 and 0x064b <= ord(chars[j]) <= 0x0652:
            j -= 1
        if j < 0:
            return False
        prev = ord(chars[j])
        return prev == 0x0640 or (prev in _ARABIC_FORMS
                                  and prev not in _RIGHT_JOINING
                                  and prev != 0x0621)

    def joins_next(idx):
        j = idx + 1
        while j < len(chars) and 0x064b <= ord(chars[j]) <= 0x0652:
            j += 1
        if j >= len(chars):
            return False
        return ord(chars[j]) in _ARABIC_FORMS and ord(chars[j]) != 0x0621

    while i < len(chars):
        ch = chars[i]
        code = ord(ch)
        if code == 0x0644 and i + 1 < len(chars) \
                and ord(chars[i + 1]) in _LAM_ALEF:
            isolated, final = _LAM_ALEF[ord(chars[i + 1])]
            out.append(((final if joins_prev(i) else isolated),
                        ch + chars[i + 1]))
            i += 2
            continue
        if code in _ARABIC_FORMS:
            forms = _ARABIC_FORMS[code]
            prev_join, next_join = joins_prev(i), joins_next(i)
            if prev_join and next_join and forms[3]:
                shaped = forms[3]
            elif prev_join and forms[1]:
                shaped = forms[1]
            elif next_join and forms[2]:
                shaped = forms[2]
            else:
                shaped = forms[0]
            out.append((shaped, ch))
        else:
            out.append((code, ch))
        i += 1
    return out


def _load_font(kind: str) -> dict:
    if kind in _font_cache:
        return _font_cache[kind]
    filename, base_name, subtype = _FONT_FILES[kind]
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "assets", "fonts", filename)
    with open(path, "rb") as handle:
        data = handle.read()
    num_tables = struct.unpack(">H", data[4:6])[0]
    tables = {}
    for idx in range(num_tables):
        off = 12 + idx * 16
        tag = data[off:off + 4].decode("latin-1")
        _checksum, table_off, length = struct.unpack(
            ">III", data[off + 4:off + 16])
        tables[tag] = (table_off, length)
    units = struct.unpack(
        ">H", data[tables["head"][0] + 18:tables["head"][0] + 20])[0]
    num_glyphs = struct.unpack(
        ">H", data[tables["maxp"][0] + 4:tables["maxp"][0] + 6])[0]
    num_h = struct.unpack(
        ">H", data[tables["hhea"][0] + 34:tables["hhea"][0] + 36])[0]
    hmtx_off = tables["hmtx"][0]
    widths = []
    for gid in range(num_glyphs):
        src = min(gid, num_h - 1)
        widths.append(struct.unpack(
            ">H", data[hmtx_off + src * 4:hmtx_off + src * 4 + 2])[0]
            * 1000 // units)
    cmap_off = tables["cmap"][0]
    num_sub = struct.unpack(">H", data[cmap_off + 2:cmap_off + 4])[0]
    cmap = {}
    for idx in range(num_sub):
        _platform, _encoding, sub_off = struct.unpack(
            ">HHI", data[cmap_off + 4 + idx * 8:cmap_off + 12 + idx * 8])
        fmt = struct.unpack(
            ">H", data[cmap_off + sub_off:cmap_off + sub_off + 2])[0]
        base = cmap_off + sub_off
        if fmt == 12:
            n_groups = struct.unpack(">I", data[base + 12:base + 16])[0]
            for g in range(n_groups):
                start, end, gid = struct.unpack(
                    ">III", data[base + 16 + g * 12:base + 28 + g * 12])
                for code in range(start, end + 1):
                    cmap[code] = gid + (code - start)
        elif fmt == 4:
            seg_count = struct.unpack(
                ">H", data[base + 6:base + 8])[0] // 2
            end_off = base + 14
            start_off = end_off + 2 * seg_count + 2
            delta_off = start_off + 2 * seg_count
            range_off = delta_off + 2 * seg_count
            for seg in range(seg_count):
                end_code = struct.unpack(
                    ">H", data[end_off + seg * 2:end_off + seg * 2 + 2])[0]
                start_code = struct.unpack(
                    ">H",
                    data[start_off + seg * 2:start_off + seg * 2 + 2])[0]
                delta = struct.unpack(
                    ">h",
                    data[delta_off + seg * 2:delta_off + seg * 2 + 2])[0]
                range_offset = struct.unpack(
                    ">H",
                    data[range_off + seg * 2:range_off + seg * 2 + 2])[0]
                for code in range(start_code, min(end_code, 0xFFFE) + 1):
                    if range_offset == 0:
                        gid = (code + delta) & 0xFFFF
                    else:
                        glyph_index_off = (range_off + seg * 2
                                           + range_offset
                                           + (code - start_code) * 2)
                        gid = struct.unpack(
                            ">H", data[glyph_index_off:
                                       glyph_index_off + 2])[0]
                        if gid:
                            gid = (gid + delta) & 0xFFFF
                    if gid:
                        cmap[code] = gid
    font = {"data": data, "cmap": cmap, "widths": widths,
            "base_name": base_name, "subtype": subtype}
    _font_cache[kind] = font
    return font


def _text_runs(text: str) -> list[tuple[str, list[tuple[int, str]]]]:
    """Split a line into visual-order (font, [(codepoint, original)])
    runs. Arabic runs are shaped and reversed; numbers, dates and
    Latin stay LTR; token order reverses for RTL lines."""
    tokens: list[tuple[str, str]] = []
    current, current_kind = "", None
    for ch in text:
        if _is_arabic_char(ch):
            kind = "arabic"
        elif "\u4e00" <= ch <= "\u9fff":
            kind = "cjk"
        else:
            kind = "latin"
        if kind != current_kind and current:
            tokens.append((current_kind, current))
            current = ""
        current_kind = kind
        current += ch
    if current:
        tokens.append((current_kind, current))
    rtl = any(kind == "arabic" for kind, _ in tokens)
    if rtl:
        tokens = list(reversed(tokens))
        # Mirror brackets in RTL context.
        mirror = str.maketrans("()[]{}", ")(][}{")
        tokens = [(kind, token.translate(mirror)
                   if kind == "latin" else token)
                  for kind, token in tokens]
    runs = []
    for kind, token in tokens:
        if kind == "arabic":
            shaped = _shape_arabic(token)
            runs.append((kind, list(reversed(shaped))))
        else:
            runs.append((kind, [(ord(ch), ch) for ch in token]))
    return runs


_INVOICE_LABELS = {
    "ar": {"title": "فاتورة", "seller": "البائع",
           "seller_tax": "الرقم الضريبي للبائع", "buyer": "المشتري",
           "plan": "الباقة", "period": "المدة", "days": "يوم",
           "subtotal": "المبلغ قبل الضريبة", "tax": "الضريبة",
           "total": "الإجمالي", "issued": "تاريخ الإصدار",
           "due": "تاريخ الاستحقاق", "paid": "تاريخ السداد",
           "method": "طريقة الدفع", "reference": "مرجع الدفع",
           "status": "الحالة", "monthly": "شهري", "annual": "سنوي",
           "note": "ليست فاتورة ضريبية معتمدة من زاتكا ما لم تُهيأ "
                   "وتُعتمد لاحقاً وفق المتطلبات الرسمية."},
    "en": {"title": "Invoice", "seller": "Seller",
           "seller_tax": "Seller tax number", "buyer": "Buyer",
           "plan": "Plan", "period": "Period", "days": "days",
           "subtotal": "Subtotal", "tax": "Tax", "total": "Total",
           "issued": "Issued", "due": "Due", "paid": "Paid",
           "method": "Payment method", "reference": "Reference",
           "status": "Status", "monthly": "Monthly", "annual": "Annual",
           "note": "Not a ZATCA tax invoice unless separately "
                   "configured and approved."},
    "zh": {"title": "发票", "seller": "卖方",
           "seller_tax": "卖方税号", "buyer": "买方",
           "plan": "套餐", "period": "期限", "days": "天",
           "subtotal": "税前金额", "tax": "税额", "total": "总计",
           "issued": "开票日期", "due": "到期日期", "paid": "付款日期",
           "method": "付款方式", "reference": "付款参考号",
           "status": "状态", "monthly": "月度", "annual": "年度",
           "note": "除非另行配置并批准, 否则不是 ZATCA 税务发票."},
}


def invoice_pdf(invoice: dict, lang: str = "ar") -> bytes:
    """Invoice PDF with embedded subset fonts.

    Arabic is shaped (presentation forms, lam-alef) and laid out
    RTL with numbers/dates kept LTR; English/Chinese are LTR.
    A ToUnicode map preserves the original text for extraction.
    Plain invoice only -- no ZATCA compliance is claimed.
    """
    labels = _INVOICE_LABELS.get(lang, _INVOICE_LABELS["ar"])
    rtl = lang == "ar"
    period = labels.get(invoice.get("billing_period") or "",
                        invoice.get("billing_period") or "-")
    lines = [
        f"Saudi Business AI - {labels['title']}",
        f"{labels['title']}: {invoice.get('invoice_number')}",
        f"{labels['seller']}: {invoice.get('seller_name') or '-'}",
        f"{labels['seller_tax']}: "
        f"{invoice.get('seller_tax_number') or '-'}",
        f"{labels['buyer']}: "
        f"{invoice.get('buyer_name') or invoice.get('company_name') or '-'}",
        f"{labels['plan']}: {invoice.get('plan_code') or '-'}",
        f"{labels['period']}: {period} "
        f"({invoice.get('duration_days') or '-'} {labels['days']})",
        f"{labels['subtotal']}: {invoice.get('subtotal_amount')} "
        f"{invoice.get('currency')}",
        f"{labels['tax']}: {invoice.get('tax_amount')} "
        f"({invoice.get('tax_rate_percent')})",
        f"{labels['total']}: {invoice.get('amount')} "
        f"{invoice.get('currency')}",
        f"{labels['issued']}: {invoice.get('issued_at')}",
        f"{labels['due']}: {invoice.get('due_at') or '-'}",
        f"{labels['paid']}: {invoice.get('paid_at') or '-'}",
        f"{labels['method']}: {invoice.get('payment_method') or '-'}",
        f"{labels['reference']}: "
        f"{invoice.get('payment_reference') or '-'}",
        f"{labels['status']}: {invoice.get('status')}",
        labels["note"],
    ]
    font_size = 12
    used: dict[str, dict[int, str]] = {}
    rendered_lines = []
    for line in lines:
        runs = []
        for kind, glyphs in _text_runs(line):
            font = _load_font(kind)
            encoded = []
            for codepoint, original in glyphs:
                gid = font["cmap"].get(codepoint, 0)
                encoded.append(gid)
                if gid:
                    used.setdefault(kind, {})[gid] = original
            width = sum(font["widths"][gid] if gid < len(font["widths"])
                        else 500 for gid in encoded) * font_size / 1000
            runs.append((kind, encoded, width))
        rendered_lines.append(runs)
    kinds = [kind for kind in ("latin", "arabic", "cjk") if kind in used]
    if not kinds:
        kinds = ["latin"]
        used["latin"] = {}
    # Object layout: 1 catalog, 2 pages, 3 page, 4 content, then
    # per font: Type0, CIDFont, descriptor, font file, ToUnicode.
    font_objects = {}
    next_obj = 5
    for kind in kinds:
        font_objects[kind] = {"type0": next_obj, "cid": next_obj + 1,
                              "descriptor": next_obj + 2,
                              "file": next_obj + 3,
                              "tounicode": next_obj + 4}
        next_obj += 5
    content_parts = []
    y = 790
    for runs in rendered_lines:
        gap = 3 if rtl else 0
        total_width = sum(width for _k, _e, width in runs) \
            + gap * max(0, len(runs) - 1)
        x = 539 - total_width if rtl else 56
        for kind, encoded, width in runs:
            hex_glyphs = "".join(f"{gid:04X}" for gid in encoded)
            content_parts.append(
                f"BT /F{kinds.index(kind) + 1} {font_size} Tf "
                f"{x:.1f} {y} Td <{hex_glyphs}> Tj ET")
            x += width + gap
        y -= 24
    stream = zlib.compress("\n".join(content_parts).encode())
    objects: dict[int, bytes] = {}
    font_refs = " ".join(
        f"/F{index + 1} {font_objects[kind]['type0']} 0 R"
        for index, kind in enumerate(kinds))
    objects[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[2] = b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"
    objects[3] = (
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        f"/Contents 4 0 R /Resources << /Font << {font_refs} >> >> >>"
    ).encode()
    objects[4] = (b"<< /Length " + str(len(stream)).encode()
                  + b" /Filter /FlateDecode >>\nstream\n" + stream
                  + b"\nendstream")
    for kind in kinds:
        font = _load_font(kind)
        refs = font_objects[kind]
        glyphs_used = used.get(kind, {})
        width_entries = " ".join(
            f"{gid} [{font['widths'][gid] if gid < len(font['widths']) else 500}]"
            for gid in sorted(glyphs_used))
        objects[refs["type0"]] = (
            f"<< /Type /Font /Subtype /Type0 "
            f"/BaseFont /{font['base_name']} /Encoding /Identity-H "
            f"/DescendantFonts [{refs['cid']} 0 R] "
            f"/ToUnicode {refs['tounicode']} 0 R >>").encode()
        objects[refs["cid"]] = (
            f"<< /Type /Font /Subtype /{font['subtype']} "
            f"/BaseFont /{font['base_name']} "
            f"/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) "
            f"/Supplement 0 >> /FontDescriptor {refs['descriptor']} 0 R "
            f"/DW 500 /W [{width_entries}] >>").encode()
        compressed_font = zlib.compress(font["data"])
        font_file_key = ("FontFile3" if font["subtype"] == "CIDFontType0"
                         else "FontFile2")
        subtype_entry = (" /Subtype /OpenType"
                         if font["subtype"] == "CIDFontType0" else "")
        objects[refs["descriptor"]] = (
            f"<< /Type /FontDescriptor /FontName /{font['base_name']} "
            f"/Flags 4 /FontBBox [0 -200 1000 900] /ItalicAngle 0 "
            f"/Ascent 800 /Descent -200 /CapHeight 700 /StemV 80 "
            f"/{font_file_key} {refs['file']} 0 R >>").encode()
        objects[refs["file"]] = (
            b"<< /Length " + str(len(compressed_font)).encode()
            + subtype_entry.encode()
            + b" /Filter /FlateDecode /Length1 "
            + str(len(font["data"])).encode()
            + b" >>\nstream\n" + compressed_font + b"\nendstream")
        bfchar = "\n".join(
            f"<{gid:04X}> <{''.join(f'{ord(c):04X}' for c in original)}>"
            for gid, original in sorted(glyphs_used.items()))
        cmap_text = (
            "/CIDInit /ProcSet findresource begin\n"
            "12 dict begin\nbegincmap\n"
            "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) "
            "/Supplement 0 >> def\n"
            "/CMapName /Adobe-Identity-UCS def\n/CMapType 2 def\n"
            "1 begincodespacerange\n<0000> <FFFF>\n"
            "endcodespacerange\n"
            f"{len(glyphs_used)} beginbfchar\n{bfchar}\nendbfchar\n"
            "endcmap\nCMapName currentdict /CMap defineresource pop\n"
            "end\nend")
        cmap_stream = zlib.compress(cmap_text.encode())
        objects[refs["tounicode"]] = (
            b"<< /Length " + str(len(cmap_stream)).encode()
            + b" /Filter /FlateDecode >>\nstream\n" + cmap_stream
            + b"\nendstream")
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for obj_id in sorted(objects):
        offsets[obj_id] = len(pdf)
        pdf += f"{obj_id} 0 obj\n".encode() + objects[obj_id] + b"\nendobj\n"
    xref = len(pdf)
    count = max(objects) + 1
    pdf += f"xref\n0 {count}\n".encode()
    pdf += b"0000000000 65535 f \n"
    for obj_id in range(1, count):
        pdf += f"{offsets[obj_id]:010d} 00000 n \n".encode()
    pdf += (f"trailer\n<< /Size {count} /Root 1 0 R >>\n"
            f"startxref\n{xref}\n%%EOF").encode()
    return bytes(pdf)
