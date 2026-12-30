"""Phase 8 tests: plans, manual subscriptions, routing link,
manual invoices, permissions, isolation, audit, limits, languages."""
import os
import uuid
from datetime import datetime, timedelta, timezone

os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")

from fastapi.testclient import TestClient  # noqa: E402
import pytest  # noqa: E402

import app as m  # noqa: E402
import tenancy  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_db(tmp_path):
    original = m.DB_PATH
    m.DB_PATH = tmp_path / "phase8-test.db"
    m.init_db()
    yield
    m.DB_PATH = original


TAG = uuid.uuid4().hex[:8]
NOW = "2026-12-30T12:00:00+00:00"
FUTURE = "2027-12-30T12:00:00+00:00"
PAST = "2026-01-01T12:00:00+00:00"


def make_company(name, *, status="active", sub="active", expires=FUTURE,
                 plan="trial"):
    with m.db() as conn:
        tenancy.init_tenancy(conn)
        cid = tenancy.create_company(
            conn, f"{name}-{TAG}", status=status, subscription_status=sub,
            subscription_expires_at=expires)
        conn.execute(
            "UPDATE companies SET email=?, subscription_plan=?, "
            "subscription_started_at=? WHERE id=?",
            (f"{name.lower()}-{TAG}@example.sa", plan, NOW, cid))
        tenancy.set_company_specialties(conn, cid, ["telecom-networks"])
        tenancy.set_company_cities(conn, cid, ["riyadh"])
        email = f"{name.lower()}-{TAG}@example.sa"
        tenancy.create_user(conn, email, "company-pass-123",
                            role="company_admin", company_id=cid)
    return cid, email


def make_lead(distribute=True):
    with m.db() as conn:
        tenancy.init_tenancy(conn)
        cur = conn.execute(
            "INSERT INTO leads (name, phone, company, service, details, "
            "category, priority, status, follow_up, created_at, city, "
            "consent_given, consent_at, consent_text_version, "
            "request_type) VALUES (?, '0500000000', '', 'شبكة', 'يفصل', "
            "'Telecommunications', 'Normal', 'New', '', ?, 'riyadh', 1, "
            "?, 'v1', 'service')", (f"عميل-{TAG}", NOW, NOW))
        lead_id = cur.lastrowid
        result = tenancy.distribute_lead(conn, lead_id, now=NOW) \
            if distribute else None
    return lead_id, result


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


def test_commercial_plans_seeded_inactive_unapproved_and_crud():
    admin = admin_client()
    plans = {p["code"]: p for p in admin.get("/api/admin/plans").json()}
    for code in ("starter", "business", "enterprise"):
        assert plans[code]["is_active"] is False
        assert plans[code]["price_monthly_sar"] is None
        assert plans[code]["price_annual_sar"] is None
        assert plans[code]["max_requests"] is None
    created = admin.post("/api/admin/plans", json={
        "code": "growth", "name_ar": "النمو", "name_en": "Growth",
        "name_zh": "增长", "price_monthly_sar": 100,
        "price_annual_sar": 1000, "max_requests": 5, "max_users": 2,
        "duration_days": 30, "allowed_cities": ["riyadh"],
        "allowed_specialties": ["telecom-networks"],
        "features": ["dashboard"], "is_active": True})
    assert created.status_code == 200, created.text
    assert created.json()["max_requests"] == 5
    updated = admin.put("/api/admin/plans/growth",
                        json={"max_requests": 9, "price_monthly_sar": 120})
    assert updated.json()["max_requests"] == 9
    assert admin.put("/api/admin/plans/growth",
                     json={"allowed_cities": ["nowhere"]}).status_code == 422
    assert admin.post("/api/admin/plans/growth/deactivate").json()[
        "is_active"] is False
    audit = admin.get("/api/admin/audit-log").json()
    assert any(a["action"] == "plan_created" for a in audit)
    assert any(a["action"] == "plan_updated" for a in audit)


def test_subscription_lifecycle_history_and_unapproved_blocked():
    cid, _ = make_company("LifeCo", sub="expired", expires=PAST)
    pending, _ = make_company("PendingCo", status="pending")
    admin = admin_client()
    # Unapproved company can never be activated.
    assert admin.post(f"/api/admin/companies/{pending}/subscription",
                      json={"action": "activate", "plan": "monthly"}
                      ).status_code == 422
    # Inactive commercial plan cannot be activated either.
    assert admin.post(f"/api/admin/companies/{cid}/subscription",
                      json={"action": "activate", "plan": "starter"}
                      ).status_code == 422
    r = admin.post(f"/api/admin/companies/{cid}/subscription", json={
        "action": "activate", "plan": "monthly", "reason": "تجربة يدوية"})
    assert r.status_code == 200, r.text
    assert r.json()["subscription_status"] == "active"
    assert r.json()["subscription_expires_at"] > NOW
    r = admin.post(f"/api/admin/companies/{cid}/subscription", json={
        "action": "pause", "reason": "طلب الشركة"})
    assert r.json()["subscription_status"] == "paused"
    r = admin.post(f"/api/admin/companies/{cid}/subscription", json={
        "action": "renew", "plan": "annual", "reason": "تجديد يدوي"})
    assert r.json()["subscription_status"] == "active"
    assert r.json()["subscription_plan"] == "annual"
    r = admin.post(f"/api/admin/companies/{cid}/subscription", json={
        "action": "suspend", "reason": "مخالفة"})
    assert r.json()["subscription_status"] == "suspended"
    history = admin.get(
        f"/api/admin/companies/{cid}/subscription-history").json()
    assert [h["action"] for h in history] == [
        "suspend", "renew", "pause", "activate"]
    assert all(h["actor"] and h["created_at"] for h in history)
    assert history[-1]["reason"] == "تجربة يدوية"
    audit = admin.get("/api/admin/audit-log").json()
    assert sum(1 for a in audit if a["action"] == "company_subscription"
               and a["entity_id"] == cid) >= 4


def test_expired_paused_suspended_get_no_new_but_keep_old():
    cid, email = make_company("RouteCo")
    lead1, result = make_lead()
    assert cid in result["assigned"]
    admin = admin_client()
    for action in ("pause", "suspend", "expire"):
        admin.post(f"/api/admin/companies/{cid}/subscription",
                   json={"action": action, "reason": "اختبار"})
        _, result = make_lead()
        assert cid not in result["assigned"], action
        # Previously assigned lead is still fully accessible.
        company = company_client(email)
        ids = [x["id"] for x in
               company.get("/api/company/dashboard").json()["leads"]]
        assert lead1 in ids
    # Renewal restores routing eligibility.
    admin.post(f"/api/admin/companies/{cid}/subscription",
               json={"action": "renew", "plan": "monthly",
                     "reason": "عودة"})
    _, result = make_lead()
    assert cid in result["assigned"]


def test_plan_request_limit_and_allowed_scope_enforced():
    cid, _ = make_company("LimitCo")
    admin = admin_client()
    admin.post("/api/admin/plans", json={
        "code": "tiny", "name_ar": "صغيرة", "max_requests": 1,
        "duration_days": 30, "is_active": True,
        "allowed_cities": ["riyadh"],
        "allowed_specialties": ["telecom-networks"]})
    admin.post(f"/api/admin/companies/{cid}/subscription", json={
        "action": "activate", "plan": "tiny", "reason": "حد",
        "started_at": "2026-12-01T00:00:00+00:00"})
    _, first = make_lead()
    assert cid in first["assigned"]
    _, second = make_lead()
    assert cid not in second["assigned"]  # limit reached
    view = admin.get("/api/admin/subscriptions",
                     params={"plan": "tiny"}).json()
    row = [c for c in view["companies"] if c["id"] == cid][0]
    assert row["requests_used"] == 1


def test_manual_invoices_payment_revenue_and_audit():
    cid, email = make_company("BillCo")
    admin = admin_client()
    invoice = admin.post("/api/admin/invoices", json={
        "company_id": cid, "plan_code": "monthly", "amount": 250,
        "currency": "SAR", "status": "due",
        "due_at": "2020-01-01T00:00:00+00:00"})
    assert invoice.status_code == 200, invoice.text
    invoice = invoice.json()
    assert invoice["invoice_number"].startswith("INV-")
    assert invoice["status"] == "overdue"  # due date passed
    # Payment without a method is refused; with method it records.
    assert admin.post(f"/api/admin/invoices/{invoice['id']}/payment",
                      json={}).status_code == 422
    paid = admin.post(f"/api/admin/invoices/{invoice['id']}/payment",
                      json={"payment_method": "bank_transfer",
                            "payment_reference": "REF-1"})
    assert paid.json()["status"] == "paid"
    assert paid.json()["paid_at"] and paid.json()["recorded_by"]
    data = admin.get("/api/admin/invoices").json()
    assert data["revenue_recorded"] == [
        {"currency": "SAR", "total": 250.0, "invoices": 1}]
    assert "not_electronic" in data["revenue_note"]
    # Duplicate invoice number refused.
    assert admin.post("/api/admin/invoices", json={
        "company_id": cid, "amount": 10,
        "invoice_number": invoice["invoice_number"]}).status_code == 422
    audit = admin.get("/api/admin/audit-log").json()
    assert any(a["action"] == "invoice_created" for a in audit)
    assert any(a["action"] == "invoice_payment_recorded" for a in audit)
    # Company sees only its own invoice on اشتراكي.
    view = company_client(email).get("/api/company/subscription").json()
    assert [i["id"] for i in view["invoices"]] == [invoice["id"]]


def test_company_permissions_isolation_and_no_self_edit():
    cid_a, email_a = make_company("IsoBillA")
    cid_b, _ = make_company("IsoBillB")
    admin = admin_client()
    admin.post("/api/admin/invoices", json={
        "company_id": cid_b, "amount": 99, "status": "due"})
    company = company_client(email_a)
    view = company.get("/api/company/subscription").json()
    assert view["company_id"] == cid_a and view["invoices"] == []
    assert view["plan_code"] == "trial"
    # Company cannot touch admin billing/subscription endpoints.
    for method, path, body in (
            ("get", "/api/admin/plans", None),
            ("post", "/api/admin/plans", {"code": "x1", "name_ar": "س"}),
            ("put", "/api/admin/plans/starter", {"is_active": True}),
            ("post", f"/api/admin/companies/{cid_a}/subscription",
             {"action": "activate", "plan": "annual"}),
            ("post", "/api/admin/invoices",
             {"company_id": cid_a, "amount": 1}),
            ("get", "/api/admin/invoices", None),
            ("get", "/api/admin/subscriptions", None)):
        r = getattr(company, method)(path, json=body) if body else \
            getattr(company, method)(path)
        assert r.status_code == 403, (method, path, r.status_code)
    # No company write route for its own subscription/payment.
    assert company.post("/api/company/subscription",
                        json={"status": "active"}).status_code in (404, 405)
    anon = TestClient(m.app)
    assert anon.get("/api/company/subscription").status_code == 401
    assert anon.get("/api/admin/plans").status_code == 401


def test_company_subscription_page_trilingual_responsive():
    _, email = make_company("PageCo")
    page = company_client(email).get("/company/subscription")
    assert page.status_code == 200
    for text in ("اشتراكي", "My Subscription", "我的订阅", "viewport",
                 "@media", "/api/company/subscription"):
        assert text in page.text
    admin_page = admin_client().get("/admin/dashboard")
    for text in ("الاشتراكات والفوترة", "Subscriptions & Billing",
                 "订阅与账单", "الإيرادات المسجلة يدوياً",
                 "Manually Recorded Revenue", "手动记录收入",
                 "Starter", "Business", "Enterprise"):
        assert text in admin_page.text
