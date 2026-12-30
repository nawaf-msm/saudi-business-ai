"""Phase 9 final-review tests (local simulator only).

Everything here runs against FakeMoyasarProvider, which mimics
documented Moyasar shapes. This is NOT a real Moyasar Sandbox
test: no account/test keys are available.
"""
import os
import uuid
import zlib
from datetime import datetime, timedelta, timezone

os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")
os.environ["MOYASAR_WEBHOOK_SECRET"] = "whsec-test-only"
os.environ["MOYASAR_ENABLED_METHODS"] = "creditcard,applepay,stcpay"

from fastapi.testclient import TestClient  # noqa: E402

from test_payments import (  # noqa: E402,F401  (fixture + helpers)
    admin_client, approve_plan, checkout, company_client, isolated_db,
    make_company, paid_company, webhook)
import app as m  # noqa: E402
import payments  # noqa: E402
import tenancy  # noqa: E402

TAG = uuid.uuid4().hex[:8]


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def clear_rate_buckets():
    # Company ids repeat across isolated test databases; the
    # in-process rate limiter must not leak between tests.
    m._RATE_BUCKETS.clear()
    yield
    m._RATE_BUCKETS.clear()


def billing(company):
    return company.get("/api/company/billing").json()


def eligible(cid):
    with m.db() as conn:
        payments.init_payments(conn)
        profile = tenancy.company_profile(conn, cid)
        return tenancy._eligible(profile, payments._now(), conn)


def set_company(cid, **fields):
    assignments = ", ".join(f"{k} = ?" for k in fields)
    with m.db() as conn:
        payments.init_payments(conn)
        conn.execute(f"UPDATE companies SET {assignments} WHERE id = ?",
                     [*fields.values(), cid])


# 1: native provider statuses, separate internal status, eligibility
def test_provider_status_mapping_and_eligibility(isolated_db):
    future = (datetime.now(timezone.utc)
              + timedelta(days=10)).isoformat(timespec="seconds")
    cases = [
        # provider, internal before, expiry, expected internal, eligible
        ("initiated", "expired", "2026-01-01T00:00:00+00:00",
         "expired", False),
        ("initiated", "active", future, "active", True),
        ("trialing", "expired", future, "trial", True),
        ("active", "expired", future, "past_due", False),
        ("past_due", "active", future, "past_due", False),
        ("paused", "active", future, "paused", False),
        ("canceled", "active", future, "active", True),
        ("expired", "active", future, "expired", False),
    ]
    for provider_status, before, expiry, expected, can_route in cases:
        cid, _ = make_company(f"Map{provider_status}{before}")
        set_company(cid, subscription_status=before,
                    subscription_expires_at=expiry, grace_until=None)
        with m.db() as conn:
            payments.init_payments(conn)
            # active only counts when its cycle was collected;
            # the uncollected case is covered above.
            outcome = payments.sync_provider_status(
                conn, cid, provider_status,
                cycle_collected=(provider_status == "trialing"))
            profile = tenancy.company_profile(conn, cid)
        assert outcome["provider_status"] == provider_status
        assert profile["provider_subscription_status"] == provider_status
        assert profile["subscription_status"] == expected, provider_status
        assert eligible(cid) is can_route, provider_status
    # Collected active cycle is eligible; past_due with admin
    # grace is eligible only inside the grace window.
    cid, _ = make_company("MapActivePaid")
    set_company(cid, subscription_status="expired",
                subscription_expires_at=future)
    with m.db() as conn:
        payments.init_payments(conn)
        payments.sync_provider_status(conn, cid, "active",
                                      cycle_collected=True)
    assert eligible(cid) is True
    set_company(cid, subscription_status="past_due",
                provider_subscription_status="past_due",
                grace_until=future)
    assert eligible(cid) is True
    set_company(cid, grace_until="2026-01-01T00:00:00+00:00")
    assert eligible(cid) is False
    assert set(tenancy.PROVIDER_ELIGIBILITY) == set(
        payments.PROVIDER_SUBSCRIPTION_STATUSES)


# 2: first signup decline: initiated + payment_failed, no access
# from HTTP 201 or the browser return; retry on same signup works
def test_initial_decline_initiated_then_retry(isolated_db):
    cid, email = make_company("DeclineCo")
    approve_plan(admin_client())
    company = company_client(email)
    data = checkout(company).json()
    assert data["provider_status"] == "initiated"
    assert billing(company)["subscription_status"] == "expired"
    assert eligible(cid) is False
    sub_id = data["provider_subscription_id"]
    isolated_db.simulate(sub_id, "failed")
    assert isolated_db.subscriptions[sub_id]["status"] == "initiated"
    r, _ = webhook(company, isolated_db, sub_id)
    assert r.json()["result"] == "failed"
    view = billing(company)
    assert view["provider_subscription_status"] == "initiated"
    assert view["subscription_status"] == "expired"
    assert eligible(cid) is False
    # Browser return verification alone grants nothing either.
    r = company.post(
        f"/api/company/checkout/{data['checkout_session_id']}/verify")
    assert r.json()["status"] == "failed"
    assert billing(company)["subscription_status"] == "expired"
    # Same hosted signup retried with a working card activates.
    isolated_db.simulate(sub_id, "paid")
    r, _ = webhook(company, isolated_db, sub_id,
                   event_type="subscription_active")
    assert r.json()["result"] == "activated"
    view = billing(company)
    assert view["provider_subscription_status"] == "active"
    assert view["subscription_status"] == "active"
    assert eligible(cid) is True


# 3: duplicate renewal webhooks extend once, one cycle/tx/invoice
def test_duplicate_renewal_webhook_extends_once(isolated_db):
    cid, email, admin, company, data = paid_company(
        isolated_db, "DupRenewCo")
    sub_id = data["provider_subscription_id"]
    payment = isolated_db.simulate_renewal(sub_id, "paid")
    results = []
    for _ in range(3):
        r, _ = webhook(company, isolated_db, sub_id,
                       event_type="payment_paid",
                       payment_id=payment["id"])
        results.append(r.json()["result"])
    assert results[0] == "renewed"
    assert results[1:] == ["already_processed", "already_processed"]
    view = billing(company)
    paid_cycles = [c for c in view["billing_cycles"]
                   if c["status"] == "paid"]
    assert len(paid_cycles) == 2
    assert [c["cycle_sequence"] for c in paid_cycles] == [2, 1]
    renewal_txs = [t for t in view["transactions"] if t["is_renewal"]]
    assert len(renewal_txs) == 1
    assert renewal_txs[0]["billing_cycle_id"] == \
        paid_cycles[0]["provider_cycle_id"]
    expires_once = view["expires_at"]
    r, _ = webhook(company, isolated_db, sub_id,
                   event_type="subscription_active",
                   payment_id=payment["id"])
    assert billing(company)["expires_at"] == expires_once


# 4: renewal failure -> past_due, grace only if admin approved,
# recovery collects the same cycle and extends once
def test_renewal_failure_past_due_grace_and_recovery(isolated_db):
    cid, email, admin, company, data = paid_company(
        isolated_db, "PastDueCo")
    sub_id = data["provider_subscription_id"]
    # Period already ended when renewal fails.
    set_company(cid, subscription_expires_at="2026-01-01T00:00:00+00:00")
    payment = isolated_db.simulate_renewal(sub_id, "failed")
    r, _ = webhook(company, isolated_db, sub_id,
                   event_type="payment_failed",
                   payment_id=payment["id"])
    assert r.json()["result"] == "renewal_failed"
    view = billing(company)
    assert view["provider_subscription_status"] == "past_due"
    assert view["subscription_status"] == "past_due"
    assert view["grace_until"] is None  # no admin grace approved
    assert eligible(cid) is False
    # Admin-approved grace restores routing temporarily.
    admin.put("/api/admin/payment-settings", json={"grace_days": 5})
    payment2 = isolated_db.simulate_renewal(sub_id, "failed")
    assert payment2["billing_cycle_id"] == payment["billing_cycle_id"]
    r, _ = webhook(company, isolated_db, sub_id,
                   event_type="payment_failed",
                   payment_id=payment2["id"])
    assert r.json()["result"] == "renewal_failed"
    view = billing(company)
    assert view["grace_until"] and view["grace_until"] > payments._now()
    assert eligible(cid) is True
    # Recovery collects the same unpaid cycle.
    payment3 = isolated_db.simulate_renewal(sub_id, "paid")
    assert payment3["billing_cycle_id"] == payment["billing_cycle_id"]
    r, _ = webhook(company, isolated_db, sub_id,
                   event_type="payment_paid",
                   payment_id=payment3["id"])
    assert r.json()["result"] == "renewed"
    view = billing(company)
    assert view["provider_subscription_status"] == "active"
    assert view["subscription_status"] == "active"
    assert view["grace_until"] is None
    cycles = [c for c in view["billing_cycles"]
              if c["provider_cycle_id"] == payment["billing_cycle_id"]]
    assert len(cycles) == 1 and cycles[0]["status"] == "paid"
    expires = view["expires_at"]
    r, _ = webhook(company, isolated_db, sub_id,
                   event_type="payment_paid",
                   payment_id=payment3["id"])
    assert r.json()["result"] == "already_processed"
    assert billing(company)["expires_at"] == expires


# 5: late/conflicting events and subscription/payment mismatch
def test_late_conflicting_and_mismatched_events(isolated_db):
    cid, email, admin, company, data = paid_company(
        isolated_db, "ConflictCo")
    sub_id = data["provider_subscription_id"]
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    r, _ = webhook(company, isolated_db, sub_id,
                   event_type="subscription_past_due", created_at=old,
                   payment_id=isolated_db.subscriptions[sub_id]
                   ["payment_id"])
    assert r.json()["result"] in ("ignored_old_event",
                                  "already_processed", "pending",
                                  "provider_status_active")
    view = billing(company)
    assert view["subscription_status"] == "active"
    assert view["provider_subscription_status"] == "active"
    # Payment claiming another subscription is rejected.
    payment = isolated_db.simulate_renewal(sub_id, "paid")
    payment["subscription_id"] = "sub_someone_else"
    r, _ = webhook(company, isolated_db, sub_id,
                   event_type="payment_paid", payment_id=payment["id"])
    assert r.json()["result"] == \
        "rejected_subscription_payment_mismatch"
    payment["subscription_id"] = sub_id
    # Payment claiming another company is rejected.
    payment["metadata"] = {"company_id": "999999"}
    r, _ = webhook(company, isolated_db, sub_id,
                   event_type="payment_paid", payment_id=payment["id"])
    assert r.json()["result"] == "rejected_company_mismatch"


# 6: only renewal-capable methods; mada operational note present
def test_renewal_capable_methods_and_mada_note(isolated_db, monkeypatch):
    monkeypatch.setenv(
        "MOYASAR_ENABLED_METHODS",
        "creditcard,applepay,samsungpay,stcpay,googlepay")
    assert payments.enabled_methods() == [
        "creditcard", "applepay", "samsungpay"]
    cid, email, admin, company, data = paid_company(
        isolated_db, "MethodCo")
    view = billing(company)
    assert "stcpay" not in view["enabled_methods"]
    assert "مدى" in view["mada_renewal_note"]["ar"]
    assert "mada" in view["mada_renewal_note"]["en"]
    admin_view = admin.get("/api/admin/payments").json()
    assert "Moyasar" in admin_view["mada_renewal_note"]["en"]
    page = company.get("/company/subscription")
    assert "تأكيد دعم التجديد التلقائي عبر مدى" in page.text
    assert "confirm automatic renewal support via mada" in page.text


# 7: external plan versions are immutable price/period bindings
def test_provider_plan_versions_immutable(isolated_db):
    cid, email, admin, company, data = paid_company(
        isolated_db, "VersionCo")
    # Price change without a new external plan id is refused.
    r = admin.put("/api/admin/plans/pro",
                  json={"price_monthly_sar": 120})
    assert r.status_code == 422
    # With a new external plan id it succeeds; old version retained.
    r = admin.put("/api/admin/plans/pro", json={
        "price_monthly_sar": 120,
        "moyasar_plan_id_monthly": "plan_fake_monthly_v2"})
    assert r.status_code == 200, r.text
    versions = admin.get("/api/admin/payments").json()[
        "provider_plan_versions"]
    monthly = [v for v in versions
               if v["plan_code"] == "pro"
               and v["billing_period"] == "monthly"]
    assert [(v["provider_plan_id"], v["price_halalas"], v["is_current"])
            for v in monthly] == [
        ("plan_fake_monthly", 10000, 0),
        ("plan_fake_monthly_v2", 12000, 1)]
    # Existing subscription keeps its paid period/plan untouched.
    view = billing(company)
    assert view["subscription_status"] == "active"
    assert view["transactions"][0]["amount_halalas"] == 10000
    # Unapproved/inactive plans still cannot be sold.
    assert checkout(company, plan="starter").status_code == 422


# 8: cancel renewal keeps access until paid period end
def test_cancel_renewal_access_until_period_end(isolated_db):
    cid, email, admin, company, data = paid_company(
        isolated_db, "CancelCo")
    other_id, other_email = make_company("CancelOther")
    other = company_client(other_email)
    assert other.post(
        "/api/company/subscription/cancel-renewal").status_code == 422
    r = company.post("/api/company/subscription/cancel-renewal")
    assert r.status_code == 200, r.text
    assert r.json()["provider_status"] == "canceled"
    assert r.json()["internal_status"] == "active"
    view = billing(company)
    assert view["provider_subscription_status"] == "canceled"
    assert view["subscription_status"] == "active"
    assert view["cancel_at_period_end"] is True
    assert view["auto_renew"] is False
    assert eligible(cid) is True  # paid period remains
    set_company(cid, subscription_expires_at="2026-01-01T00:00:00+00:00")
    assert eligible(cid) is False


# 9: partial + full refund, no duplicates, no reactivation,
# append-only financial history
def test_partial_full_refund_no_duplicate_no_reactivation(isolated_db):
    cid, email, admin, company, data = paid_company(
        isolated_db, "PartialRefundCo")
    tx_id = data["transaction_id"]
    expires_before = billing(company)["expires_at"]
    r = company.post("/api/company/refund-requests", json={
        "transaction_id": tx_id, "amount_halalas": 4000,
        "reason": "جزئي"})
    assert r.status_code == 200, r.text
    refund1 = r.json()["id"]
    # Duplicate pending request refused.
    assert company.post("/api/company/refund-requests", json={
        "transaction_id": tx_id, "amount_halalas": 1000}
    ).status_code == 422
    r = admin.post(f"/api/admin/refunds/{refund1}/review",
                   json={"approve": True, "reason": "موافقة"})
    assert r.json()["status"] == "executed"
    # Re-review / duplicate execution refused.
    assert admin.post(f"/api/admin/refunds/{refund1}/review",
                      json={"approve": True}).status_code == 422
    view = billing(company)
    assert view["transactions"][0]["status"] == "partially_refunded"
    assert view["transactions"][0]["refunded_halalas"] == 4000
    assert view["invoices"][0]["status"] == "partially_refunded"
    # Refund does not reactivate or extend anything.
    assert view["expires_at"] == expires_before
    assert view["subscription_status"] == "active"
    # Remaining amount can still be refunded; over-refund cannot.
    assert company.post("/api/company/refund-requests", json={
        "transaction_id": tx_id, "amount_halalas": 6001}
    ).status_code == 422
    r = company.post("/api/company/refund-requests", json={
        "transaction_id": tx_id, "amount_halalas": 6000})
    refund2 = r.json()["id"]
    admin.post(f"/api/admin/refunds/{refund2}/review",
               json={"approve": True})
    view = billing(company)
    assert view["transactions"][0]["status"] == "refunded"
    assert view["transactions"][0]["refunded_halalas"] == 10000
    assert view["expires_at"] == expires_before
    kinds = [h["event_type"] for h in view["payment_history"]]
    assert "refund_executed_partial" in kinds
    assert "refund_executed_full" in kinds
    assert "payment_collected" in kinds
    # Financial history has no delete route.
    anon = TestClient(m.app)
    for client in (company, admin, anon):
        assert client.delete(
            f"/api/company/refund-requests/{refund1}").status_code \
            in (404, 405)
        assert client.delete(
            "/api/admin/payments").status_code in (404, 405)


# 10: subscription status webhook events sync native status
def test_subscription_status_webhook_events(isolated_db):
    cid, email, admin, company, data = paid_company(
        isolated_db, "StatusEventCo")
    sub_id = data["provider_subscription_id"]
    for status, internal, can_route in (
            ("paused", "paused", False),
            ("trialing", "trial", True),
            ("expired", "expired", False)):
        isolated_db.subscriptions[sub_id]["status"] = status
        r, _ = webhook(company, isolated_db, sub_id,
                       event_type=f"subscription_{status}",
                       payment_id="")
        # payment_id empty -> data id is subscription id
        view = billing(company)
        assert view["provider_subscription_status"] == status, r.text
        assert view["subscription_status"] == internal
        assert eligible(cid) is can_route


# 11: invoice PDF Arabic RTL + English + Chinese, embedded fonts,
# ToUnicode originals, shaped Arabic, no ZATCA claim
def _pdf_streams(pdf: bytes) -> bytes:
    out = b""
    for part in pdf.split(b"stream\n")[1:]:
        chunk = part.split(b"\nendstream")[0]
        try:
            out += zlib.decompress(chunk)
        except zlib.error:
            out += chunk
    return out


def test_invoice_pdf_trilingual_arabic_rtl(isolated_db):
    cid, email, admin, company, data = paid_company(
        isolated_db, "PdfCo")
    invoice_id = billing(company)["invoices"][0]["id"]
    for lang, marker in (("ar", "فاتورة"), ("en", "Invoice"),
                         ("zh", "发票")):
        r = company.get(f"/api/company/invoices/{invoice_id}/pdf",
                        params={"lang": lang})
        assert r.status_code == 200
        assert r.content.startswith(b"%PDF")
        assert b"/FontFile" in r.content  # embedded subset font
        assert b"/ToUnicode" in r.content
        streams = _pdf_streams(r.content)
        # Original text preserved per-glyph in ToUnicode.
        for ch in marker:
            assert ch.encode("utf-16-be").hex().upper().encode() \
                in streams.upper()
    # Arabic shaping: presentation forms + lam-alef, visual order.
    shaped = payments._shape_arabic("فاتورة")
    assert shaped[0][0] == 0xFED3  # initial feh
    assert shaped[-1][0] == 0xFE93  # teh marbuta after reh (no join)
    lam_alef = payments._shape_arabic("لا")
    assert lam_alef == [(0xFEFB, "لا")]
    runs = payments._text_runs("الإجمالي: 100.00 SAR")
    assert runs[0][0] == "latin"  # value visually left of label
    assert "100.00" in "".join(ch for _cp, ch in runs[0][1])
    assert runs[-1][0] == "arabic"
    # Numbers/dates stay LTR inside Arabic lines.
    pdf = payments.invoice_pdf(
        {"invoice_number": "INV-1", "buyer_name": "شركة الاتصالات",
         "plan_code": "pro", "billing_period": "monthly",
         "duration_days": 30, "subtotal_amount": 100.0,
         "tax_amount": 0.0, "tax_rate_percent": None, "amount": 100.0,
         "currency": "SAR", "issued_at": "2026-12-30",
         "due_at": "2027-01-06", "paid_at": "2026-12-30",
         "payment_method": "creditcard",
         "payment_reference": "pay_1", "status": "paid"}, "ar")
    streams = _pdf_streams(pdf)
    for text in ("شركة", "2026-12-30", "ليست فاتورة ضريبية معتمدة"):
        for ch in text:
            if ch == " ":
                continue
            assert ch.encode("utf-16-be").hex().upper().encode() \
                in streams.upper(), (text, ch)
