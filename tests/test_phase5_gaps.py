"""Phase 5 gap tests: (1) no matching company -> lead saved
undistributed with a clear persisted status+reason on every surface;
(2) receipt is not acceptance -- only explicit accept/reject moves
the assignment status."""
import os
import uuid

os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")

from fastapi.testclient import TestClient  # noqa: E402
import pytest  # noqa: E402

import app as m  # noqa: E402
import tenancy  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_db(tmp_path):
    original = m.DB_PATH
    m.DB_PATH = tmp_path / "phase5-gaps-test.db"
    m.init_db()
    yield
    m.DB_PATH = original


TAG = uuid.uuid4().hex[:8]
NOW = "2026-12-30T12:00:00+00:00"
BASE = {"name": "عميل اختبار", "phone": "0500000000",
        "service": "صيانة شبكة", "details": "النت يفصل عندنا في الرياض",
        "city": "riyadh", "consent_given": True}


def make_company(name, *, status="active", specialties=("telecom-networks",),
                 cities=("riyadh",)):
    with m.db() as conn:
        tenancy.init_tenancy(conn)
        cid = tenancy.create_company(conn, f"{name}-{TAG}", status=status,
                                     subscription_status="active")
        tenancy.set_company_specialties(conn, cid, list(specialties))
        tenancy.set_company_cities(conn, cid, list(cities))
        email = f"{name.lower()}-{TAG}@example.sa"
        tenancy.create_user(conn, email, "company-pass-123",
                            role="company", company_id=cid)
    return cid, email


def login(email, password="company-pass-123"):
    client = TestClient(m.app)
    r = client.post("/login", data={"email": email, "password": password},
                    follow_redirects=False)
    assert r.status_code == 303
    return client


def admin_client():
    return login(os.environ["ADMIN_EMAIL"], os.environ["ADMIN_PASSWORD"])


def test_no_matching_company_saved_with_clear_status_everywhere():
    # Only unsuitable companies exist: wrong city, wrong specialty,
    # and an unapproved one. Consent is given, yet nobody may receive it.
    make_company("WrongCity", cities=("jeddah",))
    make_company("WrongSpec", specialties=("billing-admin",))
    make_company("Pending", status="pending")
    r = TestClient(m.app).post("/api/leads", json=BASE)
    assert r.status_code == 201
    lead = r.json()
    # Response + customer summary: honest saved-but-not-shared state.
    assert lead["distribution"] == {
        "assigned_count": 0, "status": "saved_no_matching_company",
        "reason": "no_matching_company"}
    assert lead["customer_notice"] == "saved_no_matching_company"
    summary = lead["customer_summary"]
    assert summary["consent_given"] is True
    assert summary["shared"] is False and summary["shared_with_count"] == 0
    assert summary["distribution_status"] == "saved_no_matching_company"
    assert summary["distribution_reason"] == "no_matching_company"
    # Persisted on the lead; saved, zero assignments.
    with m.db() as conn:
        row = dict(conn.execute("SELECT * FROM leads WHERE id = ?",
                                (lead["id"],)).fetchone())
        n = conn.execute("SELECT COUNT(*) AS n FROM lead_assignments "
                         "WHERE lead_id = ?", (lead["id"],)).fetchone()
    assert row["distribution_status"] == "saved_no_matching_company"
    assert row["distribution_reason"] == "no_matching_company"
    assert dict(n)["n"] == 0
    # Platform-admin board data shows the same state + count.
    rows = admin_client().get("/api/leads").json()
    mine = [x for x in rows if x["id"] == lead["id"]]
    assert len(mine) == 1
    assert mine[0]["distribution_status"] == "saved_no_matching_company"
    assert mine[0]["distribution_reason"] == "no_matching_company"
    assert mine[0]["assigned_count"] == 0
    # Dashboard renders the Arabic label for this state.
    assert "محفوظ — لا توجد شركة مناسبة بعد" in m.DASHBOARD_HTML
    assert "toastNoMatch" in m.PUBLIC_HTML


def test_no_match_then_company_joins_and_redistribute_fills():
    r = TestClient(m.app).post("/api/leads", json=BASE)
    lead_id = r.json()["id"]
    assert r.json()["distribution"]["reason"] == "no_matching_company"
    cid, _ = make_company("LateJoiner")
    out = admin_client().post(f"/api/admin/leads/{lead_id}/redistribute",
                              json={})
    assert out.status_code == 200
    assert out.json()["assigned_count"] == 1
    assert out.json()["status"] == "distributed"
    # Second redistribution: already distributed, not "no matching".
    again = admin_client().post(f"/api/admin/leads/{lead_id}/redistribute",
                                json={})
    assert again.json()["assigned_count"] == 0
    assert again.json()["reason"] == "already_distributed"
    assert again.json()["status"] == "distributed"
    with m.db() as conn:
        row = dict(conn.execute(
            "SELECT distribution_status, distribution_reason FROM leads "
            "WHERE id = ?", (lead_id,)).fetchone())
    assert row == {"distribution_status": "distributed",
                   "distribution_reason": "already_distributed"}


def test_receipt_is_not_acceptance_explicit_actions_only():
    cid, email = make_company("Receiver")
    lead_id = TestClient(m.app).post("/api/leads", json=BASE).json()["id"]
    company = login(email)
    # Viewing the board records receipt but status stays 'sent'.
    rows = company.get("/api/leads").json()
    mine = [x for x in rows if x["id"] == lead_id][0]
    assert mine["assignment_received_at"]
    assert mine["assignment_status"] == "sent"
    assert mine["assignment_responded_at"] is None
    # Opening the request also only records receipt.
    opened = company.get(f"/api/company/leads/{lead_id}").json()
    assert opened["assignment"]["received_at"]
    assert opened["assignment"]["status"] == "sent"
    assert opened["assignment"]["responded_at"] is None
    # Explicit accept is the only move to 'accepted'.
    accepted = company.post(f"/api/company/leads/{lead_id}/respond",
                            json={"accept": True}).json()
    assert accepted["status"] == "accepted" and accepted["responded_at"]
    assert accepted["received_at"] <= accepted["responded_at"]


def test_receipt_then_explicit_reject_status_reflects_it():
    cid, email = make_company("Rejecter")
    lead_id = TestClient(m.app).post("/api/leads", json=BASE).json()["id"]
    company = login(email)
    opened = company.get(f"/api/company/leads/{lead_id}").json()
    assert opened["assignment"]["status"] == "sent"  # received, not accepted
    rejected = company.post(f"/api/company/leads/{lead_id}/respond",
                            json={"accept": False, "reason": "لا نغطي هذه المدينة"}).json()
    assert rejected["status"] == "rejected" and rejected["responded_at"]
    # Dashboard wording separates receipt from the explicit decision.
    assert "مستلم — بانتظار القبول أو الرفض" in m.DASHBOARD_HTML
