"""Phase 4 tests: mandatory city + explicit sharing consent."""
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
    m.DB_PATH = tmp_path / "consent-test.db"
    m.init_db()
    yield
    m.DB_PATH = original


TAG = uuid.uuid4().hex[:8]
BASE = {"name": "عميل اختبار", "phone": "0500000000",
        "service": "صيانة شبكة", "details": "النت يفصل عندنا في الرياض"}


def make_company(name, *, status="active"):
    with m.db() as conn:
        tenancy.init_tenancy(conn)
        cid = tenancy.create_company(conn, f"{name}-{TAG}", status=status,
                                     subscription_status="active")
        tenancy.set_company_specialties(conn, cid, ["telecom-networks"])
        tenancy.set_company_cities(conn, cid, ["riyadh"])
    return cid


def assignments(lead_id):
    with m.db() as conn:
        return [r[0] for r in conn.execute(
            "SELECT company_id FROM lead_assignments WHERE lead_id = ?",
            (lead_id,)).fetchall()]


def test_city_mandatory_and_must_be_approved():
    c = TestClient(m.app)
    assert c.post("/api/leads", json=BASE).status_code == 422
    assert c.post("/api/leads", json={**BASE, "city": ""}).status_code == 422
    assert c.post("/api/leads", json={**BASE, "city": "paris"}).status_code == 422
    # Nationwide is company coverage, not a customer city.
    assert c.post("/api/leads",
                  json={**BASE, "city": "all-kingdom"}).status_code == 422
    assert c.post("/api/leads",
                  json={**BASE, "request_type": "complaint"}).status_code == 422
    # Arabic city name is accepted and normalized to the slug.
    r = c.post("/api/leads", json={**BASE, "city": "الرياض"})
    assert r.status_code == 201 and r.json()["city"] == "riyadh"


def test_consent_recorded_and_distributes():
    cid = make_company("consent-co")
    c = TestClient(m.app)
    r = c.post("/api/leads", json={**BASE, "city": "riyadh",
                                   "consent_given": True})
    assert r.status_code == 201
    lead = r.json()
    assert lead["consent_given"] == 1
    assert lead["consent_at"]
    assert lead["consent_text_version"] == tenancy.CONSENT_TEXT_VERSION
    assert lead["consent_text"] == tenancy.CONSENT_TEXT_AR
    assert lead["customer_notice"] == "shared_with_matching_companies"
    assert assignments(lead["id"]) == [cid]


def test_no_consent_saved_platform_only_never_distributed():
    make_company("noconsent-co")
    c = TestClient(m.app)
    for payload in ({**BASE, "city": "riyadh"},
                    {**BASE, "city": "riyadh", "consent_given": False}):
        r = c.post("/api/leads", json=payload)
        assert r.status_code == 201
        lead = r.json()
        assert lead["consent_given"] == 0
        assert not lead["consent_at"] and not lead["consent_text"]
        assert lead["customer_notice"] == "not_shared_platform_only"
        assert lead["distribution"]["reason"] == "no_consent"
        assert assignments(lead["id"]) == []


def test_targeted_complaint_never_reaches_competitor():
    target = make_company("target-co")
    rival = make_company("rival-co")
    c = TestClient(m.app)
    r = c.post("/api/leads", json={**BASE, "city": "riyadh",
                                   "request_type": "complaint",
                                   "target_company_id": target,
                                   "consent_given": True})
    assert r.status_code == 201
    assert assignments(r.json()["id"]) == [target]
    assert rival not in assignments(r.json()["id"])
    # Unapproved target: stays for platform review, not sent to rival.
    pending = make_company("pending-co", status="pending")
    r = c.post("/api/leads", json={**BASE, "city": "riyadh",
                                   "request_type": "complaint",
                                   "target_company_id": pending,
                                   "consent_given": True})
    assert r.status_code == 201
    assert assignments(r.json()["id"]) == []
    assert r.json()["distribution"]["reason"] == "target_company_ineligible"


def test_consultation_private_no_city_no_distribution():
    make_company("consult-co")
    c = TestClient(m.app)
    # No city needed; even a forged consent flag is ignored.
    r = c.post("/api/leads", json={**BASE, "request_type": "consultation",
                                   "consent_given": True})
    assert r.status_code == 201
    lead = r.json()
    assert lead["consent_given"] == 0 and not lead["consent_text"]
    assert lead["customer_notice"] == "consultation_private"
    assert assignments(lead["id"]) == []


def test_public_form_city_type_and_unchecked_consent():
    html = TestClient(m.app).get("/").text
    assert 'id="citySelect" name="city" required' in html
    assert 'value="riyadh"' in html and 'value="all-kingdom"' not in html
    assert 'name="request_type"' in html
    assert 'value="consultation"' in html
    # Consent checkbox exists and is NOT pre-checked.
    assert 'id="consentCheck" type="checkbox"' in html
    assert 'id="consentCheck" type="checkbox" name="consent_given" checked' not in html
    assert tenancy.CONSENT_TEXT_AR[:40] in html
    assert "v1" in html
