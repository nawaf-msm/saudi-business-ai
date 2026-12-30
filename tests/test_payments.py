"""Phase 9 tests: Moyasar payments/subscriptions/invoicing.

Uses a local FakeMoyasarProvider simulating documented Moyasar
shapes. This is NOT a real Sandbox test: no Moyasar account or
test keys are available, so live Sandbox behaviour is untested.
"""
import os
import uuid
from datetime import datetime, timedelta, timezone

os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")
os.environ["MOYASAR_WEBHOOK_SECRET"] = "whsec-test-only"
os.environ["MOYASAR_ENABLED_METHODS"] = "creditcard,applepay,stcpay"

from fastapi.testclient import TestClient  # noqa: E402
import pytest  # noqa: E402

import app as m  # noqa: E402
import payments  # noqa: E402
import tenancy  # noqa: E402

TAG = uuid.uuid4().hex[:8]
SECRET = "whsec-test-only"


@pytest.fixture(autouse=True)
def isolated_db(tmp_path):
    original = m.DB_PATH
    m.DB_PATH = tmp_path / "phase9-test.db"
    m.PAYMENT_PROVIDER_OVERRIDE = payments.FakeMoyasarProvider()
    m.init_db()
    yield m.PAYMENT_PROVIDER_OVERRIDE
    m.DB_PATH = original
    m.PAYMENT_PROVIDER_OVERRIDE = None


def make_company(name, *, status="active"):
    with m.db() as conn:
        payments.init_payments(conn)
        cid = tenancy.create_company(
            conn, f"{name}-{TAG}", status=status,
            subscription_status="expired",
            subscription_expires_at="2026-01-01T00:00:00+00:00")
        email = f"{name.lower()}-{TAG}@example.sa"
        conn.execute("UPDATE companies SET email=? WHERE id=?",
                     (email, cid))
        tenancy.set_company_specialties(conn, cid, ["telecom-networks"])
        tenancy.set_company_cities(conn, cid, ["riyadh"])
        tenancy.create_user(conn, email, "company-pass-123",
                            role="company_admin", company_id=cid)
    return cid, email


def admin_client():
    client = TestClient(m.app)
    r = client.post("/login", data={"email": os.environ["ADMIN_EMAIL"],
                                    "password": os.environ["ADMIN_PASSWORD"]},
                    follow_redirects=False)
    assert r.status_code == 303
    return client


def company_client(email):
    client = TestClient(m.app)
    r = client.post("/company/login",
                    data={"email": email, "password": "company-pass-123"},
                    follow_redirects=False)
    assert r.status_code == 303
    return client


def approve_plan(admin, code="pro", monthly=100, annual=1000):
    r = admin.post("/api/admin/plans", json={
        "code": code, "name_ar": "احترافية", "name_en": "Pro",
        "name_zh": "专业版", "price_monthly_sar": monthly,
        "price_annual_sar": annual, "duration_days": 30,
        "moyasar_plan_id_monthly": "plan_fake_monthly",
        "moyasar_plan_id_annual": "plan_fake_annual",
        "is_active": True})
    if r.status_code == 422:  # plan already approved in this DB
        r = admin.put(f"/api/admin/plans/{code}", json={
            "price_monthly_sar": monthly, "price_annual_sar": annual,
            "is_active": True})
    assert r.status_code == 200, r.text
    return r.json()


def checkout(company, plan="pro", period="monthly", **extra):
    return company.post("/api/company/checkout", json={
        "plan_code": plan, "billing_period": period,
        "terms_accepted": True, **extra})


def webhook(client, provider, sub_id, *, event_id=None, event_type=None,
            secret=SECRET, created_at=None, payment_id=None):
    sub = provider.subscriptions[sub_id]
    pid = payment_id or sub["payment_id"]
    if event_type is None:
        event_type = ("subscription_active" if sub["status"] == "active"
                      else "payment_failed")
    payload = {
        "id": event_id or f"evt-{uuid.uuid4().hex[:10]}",
        "type": event_type, "secret_token": secret,
        "data": {"id": pid, "subscription_id": sub_id,
                 "metadata": dict(sub["metadata"])},
    }
    if created_at:
        payload["created_at"] = created_at
    return client.post("/api/payments/webhook/moyasar", json=payload), payload


def paid_company(isolated_db, name="PayCo", period="monthly"):
    cid, email = make_company(name)
    admin = admin_client()
    approve_plan(admin)
    company = company_client(email)
    r = checkout(company, period=period)
    assert r.status_code == 200, r.text
    data = r.json()
    isolated_db.simulate(data["provider_subscription_id"], "paid")
    r, _ = webhook(company, isolated_db,
                   data["provider_subscription_id"])
    assert r.status_code == 200, r.text
    assert r.json()["result"] == "activated"
    return cid, email, admin, company, data


# 1-4: checkout session, correct plan, inactive plan, price tampering
def test_checkout_session_plan_inactive_and_price_tamper(isolated_db):
    cid, email = make_company("CheckoutCo")
    admin = admin_client()
    approve_plan(admin)
    company = company_client(email)
    # Unapproved commercial plans cannot be bought.
    assert checkout(company, plan="starter").status_code == 422
    # Terms are mandatory.
    assert company.post("/api/company/checkout", json={
        "plan_code": "pro", "billing_period": "monthly",
        "terms_accepted": False}).status_code == 422
    # Client-sent amount/currency are ignored; server price wins.
    r = checkout(company, amount=1, amount_halalas=100, currency="USD")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["amount_halalas"] == 10000  # 100 SAR from DB
    assert data["currency"] == "SAR"
    assert data["checkout_url"].startswith(
        "https://checkout.moyasar.com/subscriptions/")
    assert data["status"] == "pending"
    # Return page alone does not activate.
    view = company.get("/api/company/billing").json()
    assert view["subscription_status"] == "expired"
    assert view["enabled_methods"] == ["creditcard", "applepay"]
    assert "stcpay" not in view["enabled_methods"]


def test_unapproved_company_cannot_checkout(isolated_db):
    _, email = make_company("PendingPayCo", status="pending")
    approve_plan(admin_client())
    assert checkout(company_client(email)).status_code == 422


# 5,13,17: paid (fake) activates only after verification + invoice
def test_paid_activation_invoice_and_method_label(isolated_db):
    cid, email, admin, company, data = paid_company(isolated_db)
    view = company.get("/api/company/billing").json()
    assert view["subscription_status"] == "active"
    assert view["plan_code"] == "pro"
    assert view["next_renewal_at"] == view["expires_at"]
    assert "1234" in view["payment_method_label"]
    assert "XXXX" not in view["payment_method_label"]
    tx = view["transactions"][0]
    assert tx["status"] == "paid" and tx["paid_at"]
    invoice = view["invoices"][0]
    assert invoice["status"] == "paid"
    assert invoice["amount"] == 100.0
    assert invoice["subtotal_amount"] == 100.0
    assert invoice["tax_amount"] == 0.0
    assert invoice["tax_rate_percent"] is None  # never assumed
    assert invoice["payment_reference"] == tx["provider_payment_id"]
    detail = company.get(f"/api/company/invoices/{invoice['id']}").json()
    assert detail["is_tax_invoice"] is False
    assert detail["zatca_claim"] == "not_claimed"
    pdf = company.get(f"/api/company/invoices/{invoice['id']}/pdf")
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF")
    page = company.get(f"/company/invoices/{invoice['id']}?lang=en")
    assert "Invoice" in page.text and "ZATCA" in page.text


# 6-7: failed and pending payments do not activate
def test_failed_and_pending_do_not_activate(isolated_db):
    cid, email = make_company("FailCo")
    approve_plan(admin_client())
    company = company_client(email)
    data = checkout(company).json()
    isolated_db.simulate(data["provider_subscription_id"], "pending")
    r = company.post(
        f"/api/company/checkout/{data['checkout_session_id']}/verify")
    assert r.json()["status"] == "pending"
    assert company.get("/api/company/billing").json()[
        "subscription_status"] == "expired"
    isolated_db.simulate(data["provider_subscription_id"], "failed")
    r, _ = webhook(company, isolated_db, data["provider_subscription_id"])
    assert r.json()["result"] == "failed"
    view = company.get("/api/company/billing").json()
    assert view["subscription_status"] == "expired"
    assert view["transactions"][0]["status"] == "failed"
    assert "declined" in view["transactions"][0]["failure_reason"]
    assert any(n["kind"] == "payment_failed"
               for n in view["payment_notifications"])


# 8-11: webhook verification, forgery, duplicates, old events
def test_webhook_forgery_duplicate_and_old_event(isolated_db):
    cid, email, admin, company, data = paid_company(isolated_db, "HookCo")
    sub_id = data["provider_subscription_id"]
    # Forged secret is rejected.
    r, _ = webhook(company, isolated_db, sub_id, secret="wrong")
    assert r.status_code == 401
    # Duplicate event processed once.
    r1, payload = webhook(company, isolated_db, sub_id,
                          event_id="evt-dup-1")
    assert r1.json()["result"] in ("already_processed", "activated")
    r2 = company.post("/api/payments/webhook/moyasar", json=payload)
    assert r2.json()["result"] == "already_processed"
    # Old failed event cannot cancel the newer paid subscription.
    old = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    r3, _ = webhook(company, isolated_db, sub_id, event_id="evt-old-1",
                    event_type="payment_failed", created_at=old)
    assert r3.json()["result"] == "ignored_old_event"
    view = company.get("/api/company/billing").json()
    assert view["subscription_status"] == "active"
    # Amount mismatch is rejected even with a valid secret.
    payment = isolated_db.payments[
        isolated_db.subscriptions[sub_id]["payment_id"]]
    payment["amount"] = 1
    r4, _ = webhook(company, isolated_db, sub_id, event_id="evt-amt-1")
    assert r4.json()["result"] == "rejected_amount_or_currency"
    payment["amount"] = 10000


# 12,20,21: correct company linkage, permissions, isolation
def test_permissions_isolation_and_no_self_edit(isolated_db):
    cid_a, email_a, admin, company_a, data = paid_company(
        isolated_db, "IsoPayA")
    cid_b, email_b = make_company("IsoPayB")
    company_b = company_client(email_b)
    view_b = company_b.get("/api/company/billing").json()
    assert view_b["transactions"] == [] and view_b["invoices"] == []
    invoice_id = company_a.get("/api/company/billing").json()[
        "invoices"][0]["id"]
    assert company_b.get(
        f"/api/company/invoices/{invoice_id}").status_code == 404
    assert company_b.get(
        f"/api/company/invoices/{invoice_id}/pdf").status_code == 404
    tx_id = data["transaction_id"]
    assert company_b.post("/api/company/refund-requests", json={
        "transaction_id": tx_id}).status_code == 404
    for method, path, body in (
            ("get", "/api/admin/payments", None),
            ("put", "/api/admin/payment-settings", {"grace_days": 3}),
            ("post", "/api/admin/refunds/1/review", {"approve": True})):
        r = getattr(company_b, method)(path, json=body) if body else \
            getattr(company_b, method)(path)
        assert r.status_code == 403, (method, path)
    anon = TestClient(m.app)
    assert anon.get("/api/company/billing").status_code == 401
    assert anon.get("/api/admin/payments").status_code == 401
    assert anon.post("/api/payments/webhook/moyasar",
                     json={"id": "x", "type": "payment_paid",
                           "secret_token": "no", "data": {}}
                     ).status_code == 401


# 14-16: monthly/annual renewal, failed renewal + grace, expiry
def test_renewal_success_failure_grace_and_expiry(isolated_db):
    cid, email, admin, company, data = paid_company(isolated_db, "RenewCo")
    sub_id = data["provider_subscription_id"]
    before = company.get("/api/company/billing").json()["expires_at"]
    # Successful auto-renewal: new payment id on same subscription.
    payment = isolated_db.simulate_renewal(sub_id, "paid")
    r, _ = webhook(company, isolated_db, sub_id,
                   event_type="payment_paid", payment_id=payment["id"])
    assert r.json()["result"] == "renewed"
    view = company.get("/api/company/billing").json()
    assert view["expires_at"] > before
    assert any(n["kind"] == "renewal_succeeded"
               for n in view["payment_notifications"])
    # Failed renewal is never recorded as success.
    payment = isolated_db.simulate_renewal(sub_id, "failed")
    r, _ = webhook(company, isolated_db, sub_id,
                   event_type="payment_failed", payment_id=payment["id"])
    assert r.json()["result"] == "renewal_failed"
    stats = admin.get("/api/admin/payments").json()["stats"]
    assert stats["renewals_succeeded"] == 1
    assert stats["renewals_failed"] == 1
    # Annual period duration.
    cid2, email2, _, company2, _ = paid_company(
        isolated_db, "AnnualCo", period="annual")
    view2 = company2.get("/api/company/billing").json()
    started = datetime.fromisoformat(view2["started_at"])
    expires = datetime.fromisoformat(view2["expires_at"])
    assert (expires - started).days == 365
    # Expiry: routing eligibility ends (Phase 8 rules), data kept.
    with m.db() as conn:
        payments.init_payments(conn)
        conn.execute(
            "UPDATE companies SET subscription_expires_at = ? WHERE id = ?",
            ("2026-01-01T00:00:00+00:00", cid2))
        profile = tenancy.company_profile(conn, cid2)
        assert tenancy._eligible(profile, payments._now(), conn) is False
        # Admin-approved grace restores eligibility temporarily.
        conn.execute("UPDATE companies SET grace_until = ? WHERE id = ?",
                     ("2999-01-01T00:00:00+00:00", cid2))
        profile = tenancy.company_profile(conn, cid2)
        assert tenancy._eligible(profile, payments._now(), conn) is True


# 18: totals/tax only from approved settings
def test_tax_only_when_admin_approves_rate(isolated_db):
    cid, email = make_company("TaxCo")
    admin = admin_client()
    approve_plan(admin)
    company = company_client(email)
    data = checkout(company).json()
    assert data["tax_sar"] == 0 and data["amount_sar"] == 100.0
    r = admin.put("/api/admin/payment-settings", json={
        "vat_enabled": True, "vat_rate_percent": 15,
        "seller_name": "Saudi Business AI", "seller_tax_number": ""})
    assert r.status_code == 200, r.text
    data = checkout(company).json()
    assert data["subtotal_sar"] == 100.0
    assert data["tax_sar"] == 15.0
    assert data["amount_sar"] == 115.0
    assert data["tax_rate_percent"] == 15.0


# 19: refund request + admin approval/rejection
def test_refund_flow_admin_only(isolated_db):
    cid, email, admin, company, data = paid_company(isolated_db, "RefundCo")
    tx_id = data["transaction_id"]
    r = company.post("/api/company/refund-requests", json={
        "transaction_id": tx_id, "reason": "لم نعد نحتاج الخدمة"})
    assert r.status_code == 200, r.text
    refund_id = r.json()["id"]
    # Company cannot execute its own refund.
    assert company.post(f"/api/admin/refunds/{refund_id}/review",
                        json={"approve": True}).status_code == 403
    r = admin.post(f"/api/admin/refunds/{refund_id}/review", json={
        "approve": True, "reason": "موافقة الإدارة"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "executed"
    assert r.json()["provider_refund_id"]
    assert r.json()["reviewed_by"]
    view = company.get("/api/company/billing").json()
    assert view["transactions"][0]["status"] == "refunded"
    assert view["invoices"][0]["status"] == "refunded"
    stats = admin.get("/api/admin/payments").json()["stats"]
    assert stats["refunded_total_sar"] == 100.0
    assert stats["successful_total_sar"] == 100.0  # gross, separate
    audit = admin.get("/api/admin/audit-log").json()
    assert any(a["action"] == "refund_executed" for a in audit)


# 22: no secret keys exposed; live keys refused locally
def test_no_secrets_exposed_and_live_keys_refused(isolated_db, monkeypatch):
    _, email = make_company("KeyCo")
    approve_plan(admin_client())
    company = company_client(email)
    view = company.get("/api/company/billing").json()
    assert "sk_" not in str(view) and "whsec" not in str(view)
    assert view["publishable_key"] == ""
    monkeypatch.setenv("MOYASAR_ENV", "live")
    monkeypatch.setenv("APP_ENV", "development")
    with pytest.raises(payments.PaymentError):
        payments.moyasar_keys()
    monkeypatch.setenv("MOYASAR_ENV", "sandbox")
    monkeypatch.setenv("MOYASAR_TEST_SECRET_KEY", "sk_live_should_refuse")
    with pytest.raises(payments.PaymentError):
        payments.moyasar_keys()


# Outage + late webhook redelivery
def test_provider_outage_and_late_webhook(isolated_db):
    cid, email = make_company("OutageCo")
    approve_plan(admin_client())
    company = company_client(email)
    isolated_db.outage = True
    assert checkout(company).status_code == 503
    isolated_db.outage = False
    data = checkout(company).json()
    isolated_db.simulate(data["provider_subscription_id"], "paid")
    # Webhook arrives while provider fetch is down: retryable.
    isolated_db.outage = True
    r, payload = webhook(company, isolated_db,
                         data["provider_subscription_id"],
                         event_id="evt-late-1")
    assert r.status_code == 503
    assert company.get("/api/company/billing").json()[
        "subscription_status"] == "expired"
    # Redelivery after recovery activates exactly once.
    isolated_db.outage = False
    r = company.post("/api/payments/webhook/moyasar", json=payload)
    assert r.json()["result"] == "activated"
    r = company.post("/api/payments/webhook/moyasar", json=payload)
    assert r.json()["result"] == "already_processed"


# 23-24: trilingual UI + admin payments section
def test_trilingual_pages_and_admin_payments(isolated_db):
    cid, email, admin, company, data = paid_company(isolated_db, "LangCo")
    page = company.get("/company/subscription")
    assert page.status_code == 200
    for text in ("الدفع والاشتراك", "Payment & Subscription", "付款与订阅",
                 "عمليات الدفع", "Payment Transactions", "付款记录",
                 "viewport", "@media", "dir=l==='ar'?'rtl':'ltr'"):
        assert text in page.text, text
    ret = company.get(
        f"/company/checkout/return?session={data['checkout_session_id']}")
    assert ret.status_code == 200
    for text in ("التحقق من الدفع", "Payment Verification", "付款验证"):
        assert text in ret.text
    admin_page = admin.get("/admin/dashboard")
    for text in ("المدفوعات الإلكترونية", "Electronic Payments",
                 "电子付款"):
        assert text in admin_page.text
    payments_view = admin.get("/api/admin/payments").json()
    assert payments_view["environment"] == "sandbox"
    assert payments_view["stats"]["successful_count"] == 1
    assert payments_view["stats"]["pending_count"] == 0
