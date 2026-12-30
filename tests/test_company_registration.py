"""Phase 3 tests: company registration, login, profile, approval."""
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
    m.DB_PATH = tmp_path / "phase3-test.db"
    m._RATE_BUCKETS.clear()
    m.init_db()
    yield
    m.DB_PATH = original


TAG = uuid.uuid4().hex[:8]


def register(client=None, email=None, **overrides):
    client = client or TestClient(m.app)
    data = {
        "name": f"شركة الاختبار {TAG}",
        "email": email or f"co-{TAG}@example.sa",
        "phone": "0501234567",
        "bio": "نبذة الشركة",
        "password": "strong-pass-123",
        "specialties": ["telecom-networks"],
        "cities": ["riyadh"],
    }
    data.update(overrides)
    return client, client.post("/company/register", data=data,
                               follow_redirects=False)


def company_login(email, password="strong-pass-123"):
    client = TestClient(m.app)
    r = client.post("/company/login",
                    data={"email": email, "password": password},
                    follow_redirects=False)
    return client, r


def admin_client():
    client = TestClient(m.app)
    r = client.post("/login",
                    data={"email": os.environ["ADMIN_EMAIL"],
                          "password": os.environ["ADMIN_PASSWORD"]},
                    follow_redirects=False)
    assert r.status_code == 303
    return client


def test_register_pending_and_login():
    email = f"pending-{TAG}@example.sa"
    _, r = register(email=email)
    assert r.status_code == 303
    assert "/company/login" in r.headers["location"]

    client, r = company_login(email)
    assert r.status_code == 303
    profile = client.get("/api/company/profile").json()
    assert profile["status"] == "pending"  # قيد المراجعة
    assert profile["email"] == email
    assert profile["phone"] == "+966501234567"
    assert profile["specialties"] == ["telecom-networks"]
    assert profile["cities"] == ["riyadh"]
    assert profile["approved_at"] is None

    # Wrong password and unknown email look identical.
    _, bad_pw = company_login(email, "wrong-password-1")
    _, unknown = company_login(f"ghost-{TAG}@example.sa")
    assert bad_pw.status_code == unknown.status_code == 401
    assert bad_pw.text == unknown.text


def test_register_validation_and_duplicate():
    email = f"dup-{TAG}@example.sa"
    _, r = register(email=email)
    assert r.status_code == 303
    # Duplicate email rejected with the same generic error page.
    _, dup = register(email=email)
    assert dup.status_code == 400
    assert email not in dup.text

    bad_cases = [
        {"email": "not-an-email"},
        {"phone": "12345"},                      # not a Saudi mobile
        {"phone": "+441234567890"},              # not Saudi
        {"password": "short1"},                  # too short
        {"password": "onlyletterslong"},         # no digit
        {"specialties": []},                     # at least one required
        {"cities": []},
        {"specialties": ["made-up-slug"]},       # not in approved list
        {"cities": ["made-up-city"]},
        {"name": "x"},
    ]
    for i, bad in enumerate(bad_cases):
        bad.setdefault("email", f"bad{i}-{TAG}@example.sa")
        _, r = register(**bad)
        assert r.status_code == 400, bad


def test_pending_company_gets_no_distribution_then_admin_approves():
    email = f"approve-{TAG}@example.sa"
    register(email=email)
    client, _ = company_login(email)
    company_id = client.get("/api/company/profile").json()["id"]

    with m.db() as conn:
        cur = conn.execute(
            "INSERT INTO leads (name, phone, company, service, details, "
            "category, priority, status, follow_up, created_at, city, "
            "consent_given, consent_at, consent_text_version, request_type) "
            "VALUES ('عميل', '0500000000', '', 'شبكة', 'النت يفصل', "
            "'Telecommunications', 'Normal', 'New', '', "
            "'2026-12-30T00:00:00+00:00', 'الرياض', 1, "
            "'2026-12-30T00:00:00+00:00', ?, 'service')",
            (tenancy.CONSENT_TEXT_VERSION,))
        lead_id = cur.lastrowid
        result = tenancy.distribute_lead(conn, lead_id)
    assert company_id not in result["assigned"]  # pending: no leads

    # A company cannot approve itself; only platform admin can.
    assert client.post(f"/api/admin/companies/{company_id}/status",
                       json={"status": "active"}).status_code == 403
    assert client.get("/api/admin/companies").status_code == 403

    admin = admin_client()
    companies = admin.get("/api/admin/companies").json()
    assert any(c["id"] == company_id and c["status"] == "pending"
               for c in companies)
    r = admin.post(f"/api/admin/companies/{company_id}/status",
                   json={"status": "active"})
    assert r.status_code == 200
    assert r.json()["status"] == "active"
    assert r.json()["approved_at"]

    with m.db() as conn:
        result = tenancy.distribute_lead(conn, lead_id)
    assert result["assigned"] == [company_id]


def test_profile_edit_cannot_forge_status_or_touch_others():
    email_a = f"edit-a-{TAG}@example.sa"
    email_b = f"edit-b-{TAG}@example.sa"
    register(email=email_a)
    register(email=email_b)
    ca, _ = company_login(email_a)
    cb, _ = company_login(email_b)
    id_a = ca.get("/api/company/profile").json()["id"]
    id_b = cb.get("/api/company/profile").json()["id"]

    # Forged fields are ignored: status/subscription/company_id.
    r = ca.put("/api/company/profile", json={
        "name": "اسم جديد", "email": email_a, "phone": "0551234567",
        "bio": "نبذة محدثة", "specialties": ["technical-support"],
        "cities": ["jeddah", "all-kingdom"],
        "status": "active", "subscription_status": "active",
        "subscription_expires_at": "2099-01-01", "company_id": id_b,
        "id": id_b, "approved_at": "2026-01-01"})
    assert r.status_code == 200
    profile = r.json()
    assert profile["id"] == id_a
    assert profile["name"] == "اسم جديد"
    assert profile["status"] == "pending"          # unchanged
    assert profile["approved_at"] is None           # unchanged
    assert profile["specialties"] == ["technical-support"]
    assert set(profile["cities"]) == {"jeddah", "all-kingdom"}

    # The other company's profile is untouched and unreachable.
    other = cb.get("/api/company/profile").json()
    assert other["id"] == id_b and other["name"] != "اسم جديد"
    assert ca.get("/api/company/profile").json()["id"] == id_a

    # Taking another company's email is rejected.
    r = ca.put("/api/company/profile", json={
        "name": "اسم جديد", "email": email_b, "phone": "0551234567",
        "bio": "", "specialties": ["technical-support"],
        "cities": ["jeddah"]})
    assert r.status_code == 400
    assert ca.get("/api/company/profile").json()["email"] == email_a

    # Unauthenticated profile access is refused.
    anon = TestClient(m.app)
    assert anon.get("/api/company/profile").status_code == 401
    assert anon.put("/api/company/profile", json={
        "name": "x y", "email": "x@y.sa", "phone": "0501234567",
        "specialties": ["other"], "cities": ["riyadh"]}).status_code == 401


def test_pages_render_trilingual():
    client = TestClient(m.app)
    for path in ("/company/register", "/company/login"):
        r = client.get(path)
        assert r.status_code == 200
        assert "Saudi Business AI" in r.text
        assert "تسجيل" in r.text or "دخول" in r.text
        assert "Company" in r.text and "企业" in r.text
    register_page = client.get("/company/register").text
    assert "telecom-networks" in register_page
    assert "all-kingdom" in register_page
    # Profile page requires company login.
    r = client.get("/company/profile", follow_redirects=False)
    assert r.status_code == 303
    assert "/company/login" in r.headers["location"]
