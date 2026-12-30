"""Phase 4 gap: customer summary after analysis (ar/en, consent/refusal)."""
import os

os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")

from fastapi.testclient import TestClient  # noqa: E402
import pytest  # noqa: E402

import app as m  # noqa: E402
import tenancy  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_db(tmp_path):
    original = m.DB_PATH
    m.DB_PATH = tmp_path / "summary-test.db"
    m.init_db()
    yield
    m.DB_PATH = original


def make_company():
    with m.db() as conn:
        tenancy.init_tenancy(conn)
        cid = tenancy.create_company(conn, "SummaryCo", status="active",
                                     subscription_status="active")
        tenancy.set_company_specialties(conn, cid, ["telecom-networks"])
        tenancy.set_company_cities(conn, cid, ["riyadh"])
    return cid


AR = {"name": "عميل", "phone": "0500000001", "service": "صيانة شبكة",
      "details": "النت يفصل عندنا من الصباح والموظفين ما يقدرون يشتغلون",
      "city": "الرياض", "request_type": "service"}
EN = {"name": "Client", "phone": "0500000002", "service": "Network support",
      "details": "Our internet keeps disconnecting since morning",
      "city": "riyadh", "request_type": "service",
      "consent_language": "en"}


def test_arabic_summary_with_consent():
    make_company()
    r = TestClient(m.app).post("/api/leads", json={**AR, "consent_given": True})
    assert r.status_code == 201
    cs = r.json()["customer_summary"]
    assert cs["specialty"] and cs["request_type"] == "service"
    assert cs["priority"] in ("Critical", "High", "Normal", "Low")
    assert "النت" in cs["summary"] and cs["status"] == "New"
    assert cs["consent_given"] is True and cs["max_companies"] == 3
    assert cs["shared_with_count"] <= 3
    # No company ids/names leak in the summary.
    assert "SummaryCo" not in str(cs) and "company_id" not in cs


def test_english_summary_refusal_not_shared():
    make_company()
    r = TestClient(m.app).post("/api/leads", json={**EN, "consent_given": False})
    assert r.status_code == 201
    cs = r.json()["customer_summary"]
    assert cs["summary"] and cs["consent_given"] is False
    assert cs["shared"] is False and cs["shared_with_count"] == 0
    assert r.json()["customer_notice"] == "not_shared_platform_only"


def test_summary_box_trilingual_in_public_page():
    html = TestClient(m.app).get("/").text
    assert 'id="summaryBox"' in html and "customer_summary" in html
    for label in ("ملخص طلبك", "Your request summary", "您的请求摘要"):
        assert label in html
