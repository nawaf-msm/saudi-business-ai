"""Phase 7 tests: platform admin dashboard, companies, leads filters,
statistics, subscriptions, audit log, permissions and isolation."""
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
    m.DB_PATH = tmp_path / "phase7-test.db"
    m.init_db()
    yield
    m.DB_PATH = original


TAG = uuid.uuid4().hex[:8]
NOW = "2026-12-30T12:00:00+00:00"


def make_company(name, *, status="active", sub="active", expires=None,
                 cities=("riyadh",), specs=("telecom-networks",)):
    with m.db() as conn:
        tenancy.init_tenancy(conn)
        cid = tenancy.create_company(
            conn, f"{name}-{TAG}", status=status, subscription_status=sub,
            subscription_expires_at=expires)
        conn.execute(
            "UPDATE companies SET email=?, phone='+966500000000', bio='نبذة' "
            "WHERE id=?", (f"{name.lower()}-{TAG}@example.sa", cid))
        tenancy.set_company_specialties(conn, cid, list(specs))
        tenancy.set_company_cities(conn, cid, list(cities))
        email = f"{name.lower()}-{TAG}@example.sa"
        tenancy.create_user(conn, email, "company-pass-123",
                            role="company_admin", company_id=cid)
    return cid, email


def make_lead(*, name="عميل", city="riyadh", category="Telecommunications",
              priority="Normal", request_type="service", consent=1,
              created=NOW, service="صيانة شبكة", distribute=True):
    with m.db() as conn:
        tenancy.init_tenancy(conn)
        cur = conn.execute(
            "INSERT INTO leads (name, phone, company, service, details, "
            "category, priority, status, follow_up, created_at, city, "
            "consent_given, consent_at, consent_text_version, consent_text, "
            "request_type, ai_analysis) VALUES "
            "(?, '0500000000', '', ?, 'النت يفصل', ?, ?, 'New', '', ?, ?, ?, "
            "?, 'v1', 'نص الموافقة', ?, ?)",
            (f"{name}-{TAG}", service, category, priority, created, city,
             consent, NOW if consent else None, request_type,
             '{"category":"Telecommunications","urgency":{"level":"High"}}'))
        lead_id = cur.lastrowid
        result = (tenancy.distribute_lead(conn, lead_id, now=NOW)
                  if distribute else None)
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


def test_admin_page_permissions_and_trilingual_responsive():
    _, email = make_company("PermCo")
    anon = TestClient(m.app)
    assert anon.get("/admin/dashboard", follow_redirects=False).status_code == 303
    assert anon.get("/api/admin/dashboard").status_code == 401
    company = company_client(email)
    for path in ("/api/admin/dashboard", "/api/admin/stats",
                 "/api/admin/companies", "/api/admin/leads",
                 "/api/admin/subscriptions", "/api/admin/audit-log"):
        assert company.get(path).status_code == 403, path
    assert company.get("/admin/dashboard", follow_redirects=False).status_code == 303
    page = admin_client().get("/admin/dashboard")
    assert page.status_code == 200
    for text in ("لوحة إدارة المنصة", "Platform Admin Dashboard",
                 "平台管理仪表板", "viewport", "@media",
                 "/api/admin/dashboard", "/api/admin/leads"):
        assert text in page.text


def test_companies_classified_approve_suspend_reject_and_audit():
    pending, _ = make_company("PendingCo", status="pending")
    active, _ = make_company("ActiveCo")
    rejected, _ = make_company("RejectedCo", status="rejected")
    suspended, _ = make_company("SuspendedCo", status="suspended")
    admin = admin_client()
    assert [c["id"] for c in admin.get(
        "/api/admin/companies", params={"status": "pending"}).json()] == [pending]
    detail = admin.get(f"/api/admin/companies/{active}").json()
    assert detail["specialties"] == ["telecom-networks"]
    assert detail["cities"] == ["riyadh"] and detail["email"]
    assert detail["subscription_started_at"]
    assert admin.post(f"/api/admin/companies/{pending}/status",
                      json={"status": "active"}).json()["status"] == "active"
    assert admin.post(f"/api/admin/companies/{active}/status",
                      json={"status": "suspended"}).json()["status"] == "suspended"
    assert admin.post(f"/api/admin/companies/{suspended}/status",
                      json={"status": "active"}).json()["status"] == "active"
    assert admin.post(f"/api/admin/companies/{rejected}/status",
                      json={"status": "bogus"}).status_code == 400
    audit = admin.get("/api/admin/audit-log").json()
    actions = [(a["action"], a["entity_id"]) for a in audit]
    assert ("company_status", pending) in actions
    assert all(a["created_at"] for a in audit)


def test_admin_leads_search_filters_detail_consent_assignments():
    cid, _ = make_company("LeadCo")
    lead1, _ = make_lead(name="أحمد", priority="High")
    make_lead(name="سارة", city="jeddah", category="Billing",
              request_type="complaint", service="فاتورة", distribute=False)
    make_lead(name="خالد", consent=0, service="بدون موافقة")
    admin = admin_client()
    assert [x["id"] for x in admin.get(
        "/api/admin/leads", params={"search": "أحمد"}).json()] == [lead1]
    assert len(admin.get("/api/admin/leads",
                         params={"city": "jeddah"}).json()) == 1
    assert len(admin.get("/api/admin/leads",
                         params={"specialty": "billing-admin"}).json()) == 1
    assert len(admin.get("/api/admin/leads",
                         params={"request_type": "complaint"}).json()) == 1
    assert len(admin.get("/api/admin/leads",
                         params={"priority": "High"}).json()) == 1
    assert len(admin.get("/api/admin/leads",
                         params={"status": "distributed"}).json()) == 1
    assert len(admin.get("/api/admin/leads", params={
        "date_from": "2026-12-30", "date_to": "2026-12-30"}).json()) == 3
    assert admin.get("/api/admin/leads", params={
        "date_from": "2027-01-01"}).json() == []
    detail = admin.get(f"/api/admin/leads/{lead1}").json()
    assert detail["ai_analysis"]["category"] == "Telecommunications"
    assert detail["consent_scope"] == "up_to_3_matching_companies"
    assert detail["consent_text"] == "نص الموافقة"
    assert detail["assignments"][0]["company_id"] == cid
    no_consent = admin.get("/api/admin/leads",
                           params={"search": "خالد"}).json()[0]
    assert no_consent["consent_scope"] == "no_consent_platform_only"
    assert no_consent["assignments"] == []


def test_other_review_redistribute_and_consent_never_bypassed():
    make_company("ReviewCo")
    other, result = make_lead(category="Other", service="شيء غامض")
    assert result["reason"] == "requires_review"
    no_consent, _ = make_lead(consent=0, service="خاص")
    admin = admin_client()
    r = admin.post(f"/api/admin/leads/{other}/redistribute",
                   json={"specialty": "telecom-networks"})
    assert r.json()["assigned_count"] == 1
    r = admin.post(f"/api/admin/leads/{no_consent}/redistribute",
                   json={"specialty": "telecom-networks"})
    assert r.json()["assigned_count"] == 0
    assert r.json()["reason"] == "no_consent"
    audit = admin.get("/api/admin/audit-log").json()
    assert any(a["action"] == "lead_redistribute" and a["entity_id"] == other
               for a in audit)


def test_platform_stats_real_counts_rates_and_response():
    cid, _ = make_company("StatsCo")
    make_company("StatsPending", status="pending")
    lead1, _ = make_lead(priority="High")
    lead2, _ = make_lead(name="ثاني")
    make_lead(name="بلا توزيع", consent=0)
    later = "2026-12-30T13:00:00+00:00"
    with m.db() as conn:
        tenancy.respond_assignment(conn, lead1, cid, accept=True, now=later)
        tenancy.respond_assignment(conn, lead2, cid, accept=False,
                                   reason="مشغولون", now=later)
        tenancy.update_processing_status(conn, lead1, cid, "contacted", now=later)
        tenancy.update_processing_status(conn, lead1, cid, "in_progress", now=later)
    stats = admin_client().get("/api/admin/stats").json()
    assert stats["companies_total"] == 2
    assert stats["companies_by_status"]["pending"] == 1
    assert stats["leads_total"] == 3
    assert stats["leads_by_city"]["riyadh"] == 3
    assert stats["leads_by_priority"]["High"] == 1
    assert stats["leads_by_specialty"]["telecom-networks"] == 3
    assert stats["leads_distributed"] == 2
    assert stats["leads_undistributed"] == 1
    assert stats["acceptance_rate"] == 0.5
    assert stats["rejection_rate"] == 0.5
    assert stats["avg_response_seconds"] == 3600
    assert stats["processing_in_progress"] == 1


def test_subscriptions_expired_expiring_plans_manual_update_audit():
    soon = (datetime.now(timezone.utc) + timedelta(days=10)).isoformat(
        timespec="seconds")
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(
        timespec="seconds")
    expiring, _ = make_company("SoonCo", expires=soon)
    expired, _ = make_company("OldCo", expires=past)
    admin = admin_client()
    data = admin.get("/api/admin/subscriptions").json()
    assert [p["code"] for p in data["plans"]] == [
        "trial", "monthly", "annual", "starter", "business", "enterprise"]
    assert all(p["price_sar"] is None for p in data["plans"])
    assert data["expiring_soon"] == [expiring]
    assert data["expired"] == [expired]
    future = (datetime.now(timezone.utc) + timedelta(days=365)).isoformat(
        timespec="seconds")
    r = admin.post(f"/api/admin/companies/{expired}/subscription", json={
        "plan": "annual", "status": "active", "expires_at": future})
    assert r.status_code == 200
    assert r.json()["subscription_plan"] == "annual"
    assert r.json()["subscription_state"] == "active"
    assert admin.post(f"/api/admin/companies/{expired}/subscription",
                      json={"plan": "bogus"}).status_code == 422
    audit = admin.get("/api/admin/audit-log").json()
    assert any(a["action"] == "company_subscription"
               and a["entity_id"] == expired for a in audit)


def test_company_isolation_from_admin_and_other_company_data():
    cid_a, email_a = make_company("IsoA")
    cid_b, _ = make_company("IsoB")
    lead, _ = make_lead()
    company = company_client(email_a)
    assert company.post(f"/api/admin/companies/{cid_b}/status",
                        json={"status": "suspended"}).status_code == 403
    assert company.post(f"/api/admin/leads/{lead}/redistribute",
                        json={}).status_code == 403
    assert company.get(f"/api/admin/companies/{cid_b}").status_code == 403
    # Own dashboard still only ever shows own assignments.
    rows = company.get("/api/company/dashboard").json()["leads"]
    assert all(r["id"] == lead for r in rows)
