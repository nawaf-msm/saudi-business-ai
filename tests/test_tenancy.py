"""Phase 2 security tests: multi-company isolation + distribution rules."""
import os
import uuid

os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")

from fastapi.testclient import TestClient  # noqa: E402

import app as m  # noqa: E402
import tenancy  # noqa: E402

import pytest


@pytest.fixture(autouse=True)
def isolated_db(tmp_path):
    original = m.DB_PATH
    m.DB_PATH = tmp_path / "tenancy-test.db"
    m.init_db()
    yield
    m.DB_PATH = original


TAG = uuid.uuid4().hex[:8]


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


def make_lead(*, category="Telecommunications", city="الرياض", consent=1,
              request_type="service", target=None):
    with m.db() as conn:
        tenancy.init_tenancy(conn)
        cur = conn.execute(
            "INSERT INTO leads (name, phone, company, service, details, "
            "category, priority, status, follow_up, created_at, city, "
            "consent_given, consent_at, consent_text_version, request_type, "
            "target_company_id) VALUES (?, ?, '', 'خدمة', 'تفاصيل', ?, "
            "'Normal', 'New', '', '2026-12-30T00:00:00+00:00', ?, ?, ?, ?, ?, ?)",
            (f"عميل-{TAG}", "0500000000", category, city, consent,
             "2026-12-30T00:00:00+00:00" if consent else None,
             tenancy.CONSENT_TEXT_VERSION if consent else "",
             request_type, target))
        return cur.lastrowid


def login(email, password="company-pass-123"):
    client = TestClient(m.app)
    r = client.post("/login", data={"email": email, "password": password},
                    follow_redirects=False)
    assert r.status_code == 303, r.status_code
    return client


def test_password_hashing():
    stored = tenancy.hash_password("secret-123")
    assert "secret-123" not in stored
    assert tenancy.verify_password("secret-123", stored)
    assert not tenancy.verify_password("wrong", stored)


def test_seed_data():
    with m.db() as conn:
        tenancy.init_tenancy(conn)
        specs = conn.execute("SELECT COUNT(*) AS n FROM specialties").fetchone()
        cities = conn.execute("SELECT COUNT(*) AS n FROM cities").fetchone()
        nationwide = conn.execute(
            "SELECT COUNT(*) AS n FROM cities WHERE is_nationwide = 1").fetchone()
    assert dict(specs)["n"] >= 8
    assert dict(cities)["n"] >= 22
    assert dict(nationwide)["n"] == 1


def test_company_isolation():
    a_id, a_email = make_company("Alpha")
    b_id, b_email = make_company("Beta")
    lead_a = make_lead()
    lead_b = make_lead()
    with m.db() as conn:
        tenancy._assign(conn, lead_a, a_id, tenancy._now())
        tenancy._assign(conn, lead_b, b_id, tenancy._now())

    ca, cb = login(a_email), login(b_email)
    ids_a = {row["id"] for row in ca.get("/api/leads").json()}
    ids_b = {row["id"] for row in cb.get("/api/leads").json()}
    assert lead_a in ids_a and lead_b not in ids_a
    assert lead_b in ids_b and lead_a not in ids_b

    # Tampering with the id in the URL must not reach the other company.
    assert ca.patch(f"/api/leads/{lead_b}/status",
                    json={"status": "Closed"}).status_code == 404
    assert ca.post(f"/api/leads/{lead_b}/analyze").status_code == 404
    assert cb.patch(f"/api/leads/{lead_a}/status",
                    json={"status": "Closed"}).status_code == 404

    # Export is scoped too.
    export_a = ca.get("/api/export.csv").text
    assert f"\n{lead_a}," in export_a or export_a.splitlines()[1].startswith(f"{lead_a},")
    assert f"\n{lead_b}," not in export_a

    # Company session cannot reach platform-admin stats.
    assert ca.get("/api/stats").status_code == 403

    # Own lead still works.
    assert ca.patch(f"/api/leads/{lead_a}/status",
                    json={"status": "In Progress"}).status_code == 200


def test_admin_sees_all_and_legacy_login():
    client = TestClient(m.app)
    r = client.post("/login",
                    data={"email": os.environ["ADMIN_EMAIL"],
                          "password": os.environ["ADMIN_PASSWORD"]},
                    follow_redirects=False)
    assert r.status_code == 303
    assert client.get("/api/stats").status_code == 200
    assert client.get("/api/leads").status_code == 200


def test_distribution_rules():
    # Unique specialty+city so companies from other tests cannot match.
    spec = ("security-surveillance",)
    exact, _ = make_company("Exact", specialties=spec, cities=("abha",))
    nationwide, _ = make_company("Nation", specialties=spec,
                                 cities=("all-kingdom",))
    inactive, _ = make_company("Inactive", status="pending",
                               specialties=spec, cities=("abha",))
    expired, _ = make_company(
        "Expired", expires="2020-01-01T00:00:00+00:00",
        specialties=spec, cities=("abha",))
    wrong_city, _ = make_company("JeddahCo", specialties=spec,
                                 cities=("jeddah",))
    wrong_spec, _ = make_company("BillingCo",
                                 specialties=("billing-admin",),
                                 cities=("abha",))

    lead = make_lead(category="Security & Surveillance", city="أبها")
    with m.db() as conn:
        result = tenancy.distribute_lead(conn, lead)
        again = tenancy.distribute_lead(conn, lead)  # no duplicates
    assert exact in result["assigned"]
    assert nationwide in result["assigned"]
    for excluded in (inactive, expired, wrong_city, wrong_spec):
        assert excluded not in result["assigned"]
    assert len(result["assigned"]) <= 3
    assert again["assigned"] == []

    # Accept/reject timestamps recorded once.
    with m.db() as conn:
        assert tenancy.respond_assignment(conn, lead, exact, accept=True)
        assert not tenancy.respond_assignment(conn, lead, exact, accept=False)
        row = conn.execute(
            "SELECT status, sent_at, responded_at FROM lead_assignments "
            "WHERE lead_id = ? AND company_id = ?", (lead, exact)).fetchone()
    row = dict(row)
    assert row["status"] == "accepted" and row["sent_at"] and row["responded_at"]


def test_distribution_guards():
    make_company("Guard")
    # No consent (unchecked by default) -> never distributed.
    assert m.LeadCreate(name="عميل", phone="0500000000",
                        service="شبكة").consent_given is False
    with m.db() as conn:
        assert tenancy.distribute_lead(
            conn, make_lead(consent=0))["reason"] == "no_consent"
        # Consultation data is never shared with companies.
        assert tenancy.distribute_lead(
            conn, make_lead(request_type="consultation"))["reason"] \
            == "consultation_not_distributed"
        # "Other" requires manual review.
        assert tenancy.distribute_lead(
            conn, make_lead(category="Other"))["reason"] == "requires_review"


def test_targeted_complaint_never_goes_to_competitor():
    target, _ = make_company("Target")
    competitor, _ = make_company("Competitor")
    lead = make_lead(request_type="complaint", target=target)
    with m.db() as conn:
        result = tenancy.distribute_lead(conn, lead)
    assert result["assigned"] == [target]
    assert competitor not in result["assigned"]
