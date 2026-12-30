import os, tempfile, uuid
os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")
os.environ["DATABASE_PATH"] = tempfile.mktemp(suffix=".db")
os.environ.pop("DATABASE_URL", None)
from fastapi.testclient import TestClient
import app as appmod

def fresh_client():
    return TestClient(appmod.app)

def register_customer(client, email=None):
    email = email or f"c-{uuid.uuid4().hex[:10]}@example.sa"
    r = client.post("/customer/register", data={
        "name": "عميل اختبار", "email": email,
        "phone": "0501234567", "password": "Password123"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    r = client.post("/customer/login", data={
        "email": email, "password": "Password123"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return email

def test_consultation_ui_three_languages_private():
    client = fresh_client()
    for lang, direction in (("ar", "rtl"), ("en", "ltr"), ("zh", "ltr")):
        r = client.get(f"/consultation?lang={lang}")
        assert r.status_code == 200 and f'dir="{direction}"' in r.text
        assert "/api/consultation" in r.text
    assert "/consultation" in client.get("/sitemap.xml").text
    assert "/consultation" in client.get("/").text

def test_customer_account_tracking_isolation():
    appmod.init_db()
    one, two = fresh_client(), fresh_client()
    register_customer(one)
    r = one.post("/api/leads", json={
        "name": "عميل اختبار", "phone": "0501234567",
        "service": "صيانة شبكة", "details": "النت يفصل",
        "city": "riyadh", "consent_given": False,
        "request_type": "service"})
    assert r.status_code == 201, r.text
    lead_id = r.json()["id"]
    mine = one.get("/api/customer/requests")
    assert mine.status_code == 200
    rows = mine.json()["requests"]
    assert [x["id"] for x in rows] == [lead_id]
    assert "company_id" not in rows[0] and "target_company_id" not in rows[0]
    assert one.get("/customer/requests").status_code == 200
    # Another customer sees nothing of the first.
    register_customer(two)
    assert two.get("/api/customer/requests").json()["requests"] == []
    # Customer role cannot reach company/admin surfaces.
    assert one.get("/api/company/dashboard").status_code == 403
    assert one.get("/api/admin/dashboard").status_code == 403
    # Company lead list is empty for a customer (no company scope).
    assert one.get("/api/leads").json() == []
    # Anonymous cannot track.
    assert fresh_client().get("/api/customer/requests").status_code == 401

def test_customer_duplicate_and_weak_rejected_generic():
    client = fresh_client()
    email = register_customer(client)
    other = fresh_client()
    r = other.post("/customer/register", data={
        "name": "عميل آخر", "email": email, "phone": "0501234567",
        "password": "Password123"}, follow_redirects=False)
    assert r.status_code == 400
    r = other.post("/customer/register", data={
        "name": "عميل آخر", "email": f"x-{uuid.uuid4().hex[:8]}@example.sa",
        "phone": "0501234567", "password": "weak"}, follow_redirects=False)
    assert r.status_code == 400
    r = other.post("/customer/login", data={
        "email": email, "password": "Wrong12345"}, follow_redirects=False)
    assert r.status_code == 401

def test_anonymous_lead_not_linked_to_customer():
    appmod.init_db()
    anon = fresh_client()
    r = anon.post("/api/leads", json={
        "name": "زائر", "phone": "0501234567", "service": "دعم فني",
        "details": "مشكلة", "city": "riyadh", "consent_given": False})
    assert r.status_code == 201
    with appmod.db() as conn:
        row = conn.execute("SELECT customer_id FROM leads WHERE id = ?",
                           (r.json()["id"],)).fetchone()
    assert row["customer_id"] is None
