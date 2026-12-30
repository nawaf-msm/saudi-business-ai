"""Phase 5 tests: smart distribution ranking, receipt, accept/reject,
urgent alert priority and manual redistribution after review."""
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
    m.DB_PATH = tmp_path / "phase5-test.db"
    m.init_db()
    yield
    m.DB_PATH = original


TAG = uuid.uuid4().hex[:8]
NOW = "2026-12-30T12:00:00+00:00"


def make_company(name, *, status="active", subscription="active",
                 expires=None, specialties=("telecom-networks",),
                 cities=("riyadh",)):
    with m.db() as conn:
        tenancy.init_tenancy(conn)
        cid = tenancy.create_company(
            conn, f"{name}-{TAG}", status=status,
            subscription_status=subscription,
            subscription_expires_at=expires)
        tenancy.set_company_specialties(conn, cid, list(specialties))
        tenancy.set_company_cities(conn, cid, list(cities))
        email = f"{name.lower()}-{TAG}@example.sa"
        tenancy.create_user(conn, email, "company-pass-123",
                            role="company", company_id=cid)
    return cid, email


def make_lead(*, category="Telecommunications", city="riyadh", consent=1,
              request_type="service", target=None, priority="Normal"):
    with m.db() as conn:
        tenancy.init_tenancy(conn)
        cur = conn.execute(
            "INSERT INTO leads (name, phone, company, service, details, "
            "category, priority, status, follow_up, created_at, city, "
            "consent_given, request_type, target_company_id) VALUES "
            "(?, '0500000000', '', 'خدمة', 'تفاصيل', ?, ?, 'New', '', ?, "
            "?, ?, ?, ?)",
            (f"عميل-{TAG}", category, priority, NOW, city, consent,
             request_type, target))
        return cur.lastrowid


def add_history(company_id, *, sent, responded=None):
    lead = make_lead()
    with m.db() as conn:
        tenancy._assign(conn, lead, company_id, sent)
        if responded:
            conn.execute(
                "UPDATE lead_assignments SET status='accepted', "
                "responded_at=? WHERE lead_id=? AND company_id=?",
                (responded, lead, company_id))


def login(email, password="company-pass-123"):
    client = TestClient(m.app)
    r = client.post("/login", data={"email": email, "password": password},
                    follow_redirects=False)
    assert r.status_code == 303
    return client


def admin_client():
    return login(os.environ["ADMIN_EMAIL"], os.environ["ADMIN_PASSWORD"])


def test_ranking_exact_then_speed_new_company_not_penalised():
    fast, _ = make_company("Fast")
    slow, _ = make_company("Slow")
    new, _ = make_company("NewCo")
    nationwide, _ = make_company("Nation", cities=("all-kingdom",))
    # Fast: 60s response. Slow: 1 day. Nationwide fastest of all but
    # exact-city match still outranks it.
    add_history(fast, sent="2026-12-29T00:00:00+00:00",
                responded="2026-12-29T00:01:00+00:00")
    add_history(slow, sent="2026-12-28T00:00:00+00:00",
                responded="2026-12-29T00:00:00+00:00")
    add_history(nationwide, sent="2026-12-29T00:00:00+00:00",
                responded="2026-12-29T00:00:10+00:00")
    lead = make_lead()
    with m.db() as conn:
        result = tenancy.distribute_lead(conn, lead, now=NOW)
    # New company gets the median response time: between fast and slow,
    # never pushed last for having no history. Nationwide excluded by
    # the three-company cap after exact-city companies.
    assert result["assigned"] == [fast, new, slow]
    assert nationwide not in result["assigned"]


def test_fair_rotation_recent_load_before_total():
    loaded, _ = make_company("Loaded")
    fresh, _ = make_company("Fresh")
    # Same response speed; Loaded has more recent assignments.
    for _ in range(3):
        add_history(loaded, sent="2026-12-29T00:00:00+00:00",
                    responded="2026-12-29T00:05:00+00:00")
    add_history(fresh, sent="2026-12-29T00:00:00+00:00",
                responded="2026-12-29T00:05:00+00:00")
    lead = make_lead()
    with m.db() as conn:
        result = tenancy.distribute_lead(conn, lead, now=NOW)
    assert result["assigned"][0] == fresh


def test_cap_three_fewer_available_and_no_duplicates():
    ids = [make_company(f"Co{i}")[0] for i in range(5)]
    lead = make_lead()
    with m.db() as conn:
        # Pre-assign the last-ranked company; distribution fills the
        # remaining slots without duplicating or wasting a slot.
        tenancy._assign(conn, lead, ids[-1], NOW)
        result = tenancy.distribute_lead(conn, lead, now=NOW)
        again = tenancy.distribute_lead(conn, lead, now=NOW)
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM lead_assignments WHERE lead_id=?",
            (lead,)).fetchone()
    assert len(result["assigned"]) == 2
    assert ids[-1] not in result["assigned"]
    assert again["assigned"] == []
    assert dict(total)["n"] == 3


def test_only_available_companies_when_fewer_than_three():
    make_company("Only1", specialties=("billing-admin",), cities=("abha",))
    make_company("Only2", specialties=("billing-admin",), cities=("abha",))
    lead = make_lead(category="Billing", city="abha")
    with m.db() as conn:
        result = tenancy.distribute_lead(conn, lead, now=NOW)
    assert len(result["assigned"]) == 2


def test_eligibility_rules():
    ok, _ = make_company("OkTrial", subscription="trial",
                         expires="2027-06-01T00:00:00+00:00")
    excluded = [
        make_company("Pending", status="pending")[0],
        make_company("Suspended", status="suspended")[0],
        make_company("Rejected", status="rejected")[0],
        make_company("Expired", expires="2026-12-30T12:00:00+00:00")[0],
        make_company("Cancelled", subscription="cancelled")[0],
        make_company("WrongCity", cities=("jeddah",))[0],
        make_company("WrongSpec", specialties=("billing-admin",))[0],
        make_company("NationWrongSpec", specialties=("billing-admin",),
                     cities=("all-kingdom",))[0],
    ]
    lead = make_lead()
    with m.db() as conn:
        result = tenancy.distribute_lead(conn, lead, now=NOW)
    assert result["assigned"] == [ok]
    for cid in excluded:
        assert cid not in result["assigned"]


def test_urgent_flag_and_company_list_order():
    cid, email = make_company("UrgentCo")
    normal = make_lead(priority="Normal")
    urgent = make_lead(priority="High")
    with m.db() as conn:
        tenancy.distribute_lead(conn, normal, now=NOW)
        result = tenancy.distribute_lead(conn, urgent, now=NOW)
        flags = {dict(r)["lead_id"]: dict(r)["alert_priority"] for r in
                 conn.execute("SELECT lead_id, alert_priority FROM "
                              "lead_assignments").fetchall()}
    assert result["urgent"] is True
    assert flags[urgent] == 1 and flags[normal] == 0
    rows = login(email).get("/api/leads").json()
    assert rows[0]["id"] == urgent  # urgent first in company board
    assert rows[0]["alert_priority"] == 1
    assert rows[0]["assignment_status"] == "sent"
    assert rows[0]["assignment_sent_at"]
    assert rows[0]["assignment_received_at"]  # viewing records receipt


def test_received_and_respond_endpoints_isolation():
    a_id, a_email = make_company("Alpha")
    b_id, b_email = make_company("Beta", cities=("jeddah",))
    lead = make_lead()
    with m.db() as conn:
        tenancy.distribute_lead(conn, lead, now=NOW)
    ca, cb = login(a_email), login(b_email)
    # Other company cannot open or respond.
    assert cb.get(f"/api/company/leads/{lead}").status_code == 404
    assert cb.post(f"/api/company/leads/{lead}/respond",
                   json={"accept": True}).status_code == 404
    # Own open records received_at once.
    opened = ca.get(f"/api/company/leads/{lead}")
    assert opened.status_code == 200
    received = opened.json()["assignment"]["received_at"]
    assert received
    assert ca.get(f"/api/company/leads/{lead}").json(
    )["assignment"]["received_at"] == received
    # Accept records responded_at; second response conflicts.
    accepted = ca.post(f"/api/company/leads/{lead}/respond",
                       json={"accept": True})
    assert accepted.status_code == 200
    body = accepted.json()
    assert body["status"] == "accepted" and body["responded_at"]
    assert body["sent_at"] and body["received_at"]
    assert ca.post(f"/api/company/leads/{lead}/respond",
                   json={"accept": False}).status_code == 409
    assert ca.post(f"/api/company/leads/{lead}/respond",
                   json={"accept": "yes"}).status_code == 422


def test_reject_records_time():
    cid, email = make_company("RejectCo")
    lead = make_lead()
    with m.db() as conn:
        tenancy.distribute_lead(conn, lead, now=NOW)
    r = login(email).post(f"/api/company/leads/{lead}/respond",
                          json={"accept": False, "reason": "خارج نطاق خدمتنا"})
    assert r.status_code == 200
    assert r.json()["status"] == "rejected" and r.json()["responded_at"]
    assert r.json()["received_at"]  # responding implies receipt


def test_other_manual_review_and_admin_redistribute():
    cid, email = make_company("ReviewCo")
    lead = make_lead(category="Other")
    with m.db() as conn:
        result = tenancy.distribute_lead(conn, lead, now=NOW)
    assert result["reason"] == "requires_review"
    assert result["assigned"] == []
    # Company cannot redistribute; admin can after choosing specialty.
    assert login(email).post(
        f"/api/admin/leads/{lead}/redistribute",
        json={"specialty": "telecom-networks"}).status_code == 403
    admin = admin_client()
    assert admin.post(f"/api/admin/leads/{lead}/redistribute",
                      json={"specialty": "other"}).status_code == 400
    assert admin.post(f"/api/admin/leads/{lead}/redistribute",
                      json={"specialty": "nope"}).status_code == 400
    r = admin.post(f"/api/admin/leads/{lead}/redistribute",
                   json={"specialty": "telecom-networks"})
    assert r.status_code == 200
    assert r.json()["assigned_count"] == 1
    # Again: no duplicate, cap respected.
    r2 = admin.post(f"/api/admin/leads/{lead}/redistribute", json={})
    assert r2.json()["assigned_count"] == 0
    with m.db() as conn:
        rows = conn.execute(
            "SELECT company_id FROM lead_assignments WHERE lead_id=?",
            (lead,)).fetchall()
    assert [dict(r)["company_id"] for r in rows] == [cid]


def test_manual_redistribute_keeps_consent_and_privacy_rules():
    make_company("GuardCo")
    admin = admin_client()
    no_consent = make_lead(category="Other", consent=0)
    consult = make_lead(category="Other", request_type="consultation")
    for lead, reason in ((no_consent, "no_consent"),
                         (consult, "consultation_not_distributed")):
        r = admin.post(f"/api/admin/leads/{lead}/redistribute",
                       json={"specialty": "telecom-networks"})
        assert r.json()["assigned_count"] == 0
        assert r.json()["reason"] == reason


def test_targeted_complaint_still_only_target():
    target, _ = make_company("Target")
    make_company("Competitor")
    lead = make_lead(request_type="complaint", target=target,
                     priority="High")
    with m.db() as conn:
        result = tenancy.redistribute_lead(conn, lead, now=NOW)
        assignment = tenancy.assignment_for(conn, lead, target)
    assert result["assigned"] == [target]
    assert assignment["alert_priority"] == 1
    assert assignment["sent_at"] == NOW
    assert assignment["received_at"] is None


def test_dashboard_has_urgent_and_respond_controls():
    assert "respondLead" in m.DASHBOARD_HTML
    assert "عاجل" in m.DASHBOARD_HTML
    assert "قبول الطلب" in m.DASHBOARD_HTML
