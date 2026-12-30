"""Phase 6 tests: independent company dashboard bound to real
assignment/lead data, stats, notifications (arrival != acceptance),
accept/reject with mandatory reason, processing lifecycle, event log,
isolation, and platform-admin monitoring."""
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
    m.DB_PATH = tmp_path / "phase6-test.db"
    m.init_db()
    yield
    m.DB_PATH = original


TAG = uuid.uuid4().hex[:8]
NOW = "2026-12-30T12:00:00+00:00"


def make_company(name, *, cities=("riyadh",)):
    with m.db() as conn:
        tenancy.init_tenancy(conn)
        cid = tenancy.create_company(conn, f"{name}-{TAG}", status="active",
                                     subscription_status="active")
        tenancy.set_company_specialties(conn, cid, ["telecom-networks"])
        tenancy.set_company_cities(conn, cid, list(cities))
        email = f"{name.lower()}-{TAG}@example.sa"
        tenancy.create_user(conn, email, "company-pass-123",
                            role="company_admin", company_id=cid)
    return cid, email


def make_lead(*, priority="Normal", request_type="service"):
    with m.db() as conn:
        tenancy.init_tenancy(conn)
        cur = conn.execute(
            "INSERT INTO leads (name, phone, company, service, details, "
            "category, priority, status, follow_up, created_at, city, "
            "consent_given, request_type) VALUES "
            "(?, '0500000000', '', 'صيانة شبكة', 'النت يفصل', "
            "'Telecommunications', ?, 'New', '', ?, 'riyadh', 1, ?)",
            (f"عميل-{TAG}", priority, NOW, request_type))
        lead_id = cur.lastrowid
        result = tenancy.distribute_lead(conn, lead_id, now=NOW)
    return lead_id, result


def login(email, password="company-pass-123"):
    client = TestClient(m.app)
    r = client.post("/company/login",
                    data={"email": email, "password": password},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/company/dashboard"
    return client


def admin_client():
    client = TestClient(m.app)
    r = client.post("/login", data={"email": os.environ["ADMIN_EMAIL"],
                                    "password": os.environ["ADMIN_PASSWORD"]},
                    follow_redirects=False)
    assert r.status_code == 303
    return client


def test_dashboard_page_login_and_trilingual_responsive():
    _, email = make_company("DashCo")
    anon = TestClient(m.app)
    r = anon.get("/company/dashboard", follow_redirects=False)
    assert r.status_code == 303 and "/company/login" in r.headers["location"]
    assert anon.get("/api/company/dashboard").status_code == 401
    page = login(email).get("/company/dashboard")
    assert page.status_code == 200
    for text in ("لوحة تحكم الشركة", "Company Dashboard", "企业仪表板",
                 "إشعار الوصول ليس قبولاً", "@media(max-width:480px)",
                 "/api/company/dashboard"):
        assert text in page.text


def test_dashboard_live_data_stats_urgent_first_notifications():
    cid, email = make_company("LiveCo")
    normal, _ = make_lead()
    urgent, _ = make_lead(priority="High")
    client = login(email)
    data = client.get("/api/company/dashboard").json()
    assert data["company"]["id"] == cid
    assert data["stats"] == {"total": 2, "new": 2, "accepted": 0,
                             "rejected": 0, "in_progress": 0, "completed": 0}
    assert [x["id"] for x in data["leads"]] == [urgent, normal]
    lead = data["leads"][0]
    assert lead["request_type"] == "service"
    assert lead["specialty"] == "telecom-networks"
    assert lead["city"] == "riyadh" and lead["priority"] == "High"
    assert lead["assignment_sent_at"] == NOW
    assert lead["assignment_status"] == "sent"
    # Arrival notification exists, urgent first, and is NOT acceptance.
    assert data["unread_notifications"] == 2
    assert data["notifications"][0]["lead_id"] == urgent
    assert data["notifications"][0]["alert_priority"] == 1
    with m.db() as conn:
        a = tenancy.assignment_for(conn, urgent, cid)
    assert a["status"] == "sent" and a["responded_at"] is None
    # Mark one read, then all read; persisted with read_at.
    nid = data["notifications"][0]["id"]
    assert client.post(f"/api/company/notifications/{nid}/read").status_code == 200
    data = client.get("/api/company/dashboard").json()
    assert data["unread_notifications"] == 1
    assert [n for n in data["notifications"] if n["id"] == nid][0]["read_at"]
    assert client.post("/api/company/notifications/read-all").json() == {"marked_read": 1}
    assert client.get("/api/company/dashboard").json()["unread_notifications"] == 0


def test_accept_processing_lifecycle_events_and_stats():
    cid, email = make_company("FlowCo")
    lead, _ = make_lead()
    client = login(email)
    # Processing before acceptance is refused.
    assert client.post(f"/api/company/leads/{lead}/processing",
                       json={"status": "contacted"}).status_code == 409
    accepted = client.post(f"/api/company/leads/{lead}/respond",
                           json={"accept": True}).json()
    assert accepted["status"] == "accepted"
    assert accepted["processing_status"] == "accepted"
    assert accepted["responded_at"] and accepted["processing_updated_at"]
    # No skipping: accepted -> in_progress/completed refused.
    for bad in ("in_progress", "completed", "unable", "accepted"):
        assert client.post(f"/api/company/leads/{lead}/processing",
                           json={"status": bad}).status_code == 409
    assert client.post(f"/api/company/leads/{lead}/processing",
                       json={"status": "bogus"}).status_code == 422
    for step in ("contacted", "in_progress"):
        r = client.post(f"/api/company/leads/{lead}/processing",
                        json={"status": step})
        assert r.status_code == 200
        assert r.json()["processing_status"] == step
        assert r.json()["processing_updated_at"]
    stats = client.get("/api/company/dashboard").json()["stats"]
    assert stats["accepted"] == 1 and stats["in_progress"] == 1
    r = client.post(f"/api/company/leads/{lead}/processing",
                    json={"status": "completed"})
    assert r.status_code == 200
    # Terminal: no further transitions.
    assert client.post(f"/api/company/leads/{lead}/processing",
                       json={"status": "unable"}).status_code == 409
    stats = client.get("/api/company/dashboard").json()["stats"]
    assert stats["completed"] == 1 and stats["in_progress"] == 0
    # Every change timestamped in the event log, in order.
    detail = client.get(f"/api/company/leads/{lead}").json()
    kinds = [(e["event_type"], e["to_status"]) for e in detail["events"]]
    assert kinds == [("assigned", "sent"), ("received", "sent"),
                     ("accepted", "accepted"), ("processing", "contacted"),
                     ("processing", "in_progress"),
                     ("processing", "completed")]
    assert all(e["created_at"] for e in detail["events"])


def test_reject_requires_reason_once_and_records_it():
    cid, email = make_company("RejCo")
    lead, _ = make_lead()
    client = login(email)
    for body in ({"accept": False}, {"accept": False, "reason": "  "}):
        assert client.post(f"/api/company/leads/{lead}/respond",
                           json=body).status_code == 422
    with m.db() as conn:
        assert tenancy.assignment_for(conn, lead, cid)["status"] == "sent"
    r = client.post(f"/api/company/leads/{lead}/respond",
                    json={"accept": False, "reason": "لا نغطي هذا النوع"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "rejected"
    assert body["rejection_reason"] == "لا نغطي هذا النوع"
    assert body["responded_at"]
    # Once only, either direction.
    assert client.post(f"/api/company/leads/{lead}/respond",
                       json={"accept": True}).status_code == 409
    assert client.post(f"/api/company/leads/{lead}/respond",
                       json={"accept": False, "reason": "ثانية"}).status_code == 409
    stats = client.get("/api/company/dashboard").json()["stats"]
    assert stats["rejected"] == 1 and stats["new"] == 0
    events = client.get(f"/api/company/leads/{lead}").json()["events"]
    rejected = [e for e in events if e["event_type"] == "rejected"]
    assert rejected and rejected[0]["note"] == "لا نغطي هذا النوع"


def test_isolation_other_company_and_forged_fields():
    a_id, a_email = make_company("Alpha6")
    b_id, b_email = make_company("Beta6", cities=("jeddah",))
    lead, _ = make_lead()
    ca, cb = login(a_email), login(b_email)
    # B sees nothing of A's lead anywhere, even by changing ids.
    assert cb.get("/api/company/dashboard").json()["leads"] == []
    assert cb.get(f"/api/company/leads/{lead}").status_code == 404
    assert cb.post(f"/api/company/leads/{lead}/respond",
                   json={"accept": True}).status_code == 404
    assert cb.post(f"/api/company/leads/{lead}/processing",
                   json={"status": "contacted"}).status_code == 404
    notif = ca.get("/api/company/dashboard").json()["notifications"][0]
    assert cb.post(f"/api/company/notifications/{notif['id']}/read").status_code == 404
    # Forged profile fields cannot change approval/subscription/company.
    profile = ca.get("/api/company/profile").json()
    r = ca.put("/api/company/profile", json={
        "name": profile["name"], "email": a_email, "phone": "0501234567",
        "bio": "نبذة", "specialties": ["telecom-networks"],
        "cities": ["riyadh"], "status": "suspended",
        "subscription_status": "cancelled", "company_id": b_id})
    assert r.status_code == 200
    after = ca.get("/api/company/profile").json()
    assert after["id"] == a_id and after["status"] == "active"
    assert after["subscription_status"] == "active"
    # Platform admin cannot use company endpoints; company cannot admin.
    assert admin_client().get("/api/company/dashboard").status_code == 403
    assert ca.get("/api/admin/companies").status_code == 403


def test_platform_admin_monitors_assignment_processing():
    cid, email = make_company("MonitorCo")
    lead, _ = make_lead(priority="High")
    client = login(email)
    client.post(f"/api/company/leads/{lead}/respond", json={"accept": True})
    client.post(f"/api/company/leads/{lead}/processing",
                json={"status": "contacted"})
    rows = admin_client().get("/api/leads").json()
    row = [x for x in rows if x["id"] == lead][0]
    assert row["assigned_count"] == 1
    assignment = row["assignments"][0]
    assert assignment["company_id"] == cid
    assert assignment["company_name"].startswith("MonitorCo")
    assert assignment["status"] == "accepted"
    assert assignment["processing_status"] == "contacted"
    assert assignment["sent_at"] == NOW
    assert assignment["responded_at"] and assignment["processing_updated_at"]
    # Company view of /api/leads stays isolated and carries processing.
    own = client.get("/api/leads").json()
    assert own[0]["processing_status"] == "contacted"
    assert own[0]["specialty"] == "telecom-networks"
