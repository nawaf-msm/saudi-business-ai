import os
import uuid

os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")
os.environ["AI_PROVIDER"] = "fallback"
os.environ["EXTERNAL_AI_ENABLED"] = "false"

from fastapi.testclient import TestClient
import pytest

import app as m
import platform_ops
import tenancy
from ui_design import DESIGN_CSS

TAG = uuid.uuid4().hex[:8]


@pytest.fixture(autouse=True)
def isolated_db(tmp_path):
    original = m.DB_PATH
    m.DB_PATH = tmp_path / "platform-ops.db"
    m._RATE_BUCKETS.clear()
    m.init_db()
    yield
    m.DB_PATH = original


def admin_client():
    client = TestClient(m.app)
    assert client.post("/login", data={
        "email": "a@b.sa", "password": "test-pass"},
        follow_redirects=False).status_code in (200, 303)
    return client


def test_event_routing_dedupe_and_redaction():
    with m.db() as conn:
        first = platform_ops.record_event(
            conn, "business_request_created", entity_type="lead", entity_id=7,
            summary="Call 0501234567 or x@example.sa; token=abc123",
            payload={"api_key": "hidden", "city": "riyadh"},
            idempotency_key="lead:7")
        second = platform_ops.record_event(
            conn, "business_request_created", entity_type="lead", entity_id=7,
            summary="duplicate", idempotency_key="lead:7")
    assert first["agent"] == "request_project"
    assert first["status"] == "recommended"
    assert "0501234567" not in first["summary"]
    assert "x@example.sa" not in first["summary"]
    assert "abc123" not in first["summary"]
    assert "hidden" not in first["payload_json"]
    assert second["deduplicated"] is True and second["id"] == first["id"]


def test_autonomy_limits_pause_and_audit():
    with m.db() as conn:
        with pytest.raises(ValueError):
            platform_ops.set_control(
                conn, "finance_assistant", autonomy_level=4)
        control = platform_ops.set_control(
            conn, "customer_operations", paused=True, autonomy_level=2)
        event = platform_ops.record_event(
            conn, "missing_information", entity_type="lead", entity_id=9,
            summary="Missing city", idempotency_key="missing:9")
        snap = platform_ops.snapshot(conn)
    assert control["paused"] is True
    assert event["status"] == "paused"
    assert snap["audit"][0]["action"] == "set_control"
    assert snap["ai_usage"]["tokens"] is None
    assert snap["ai_usage"]["estimated_cost_sar"] is None
    finance = [a for a in snap["agents"]
               if a["agent"] == "finance_assistant"][0]
    assert finance["max_autonomy"] == 1
    assert finance["tools"] == ["read_billing_summary"]


def test_command_center_requires_admin_and_controls_work():
    anon = TestClient(m.app)
    assert anon.get("/api/admin/platform-operations").status_code == 401
    page = anon.get("/admin/operations", follow_redirects=False)
    assert page.status_code == 303
    admin = admin_client()
    snap = admin.get("/api/admin/platform-operations")
    assert snap.status_code == 200, snap.text
    assert len(snap.json()["agents"]) == 8
    changed = admin.post(
        "/api/admin/platform-operations/agents/platform_supervisor/control",
        json={"paused": True, "autonomy_level": 1})
    assert changed.status_code == 200 and changed.json()["paused"] is True
    too_high = admin.post(
        "/api/admin/platform-operations/agents/finance_assistant/control",
        json={"autonomy_level": 3})
    assert too_high.status_code == 422
    for lang, marker in (("ar", "مركز قيادة عمليات المنصة"),
                         ("en", "Platform Operations Command Center")):
        html = admin.get(f"/admin/operations?lang={lang}")
        assert html.status_code == 200 and marker in html.text
        assert "ops-agents" in html.text


def test_real_flows_record_events_without_external_actions():
    client = TestClient(m.app)
    lead = client.post("/api/leads", json={
        "name": "TEST DATA", "phone": "0501234567", "company": "",
        "service": "Fiber network installation",
        "details": "Install fiber in Riyadh within 30 days",
        "request_type": "service", "city": "riyadh",
        "consent_given": False})
    assert lead.status_code == 201, lead.text
    admin = admin_client()
    snap = admin.get("/api/admin/platform-operations").json()
    types = [e["event_type"] for e in snap["events"]]
    assert "business_request_created" in types
    assert snap["measured"]["leads"] == 1
    assert all("0501234567" not in e["summary"] for e in snap["events"])


def test_company_cannot_access_command_center():
    with m.db() as conn:
        cid = tenancy.create_company(
            conn, f"OpsCo-{TAG}", status="active",
            subscription_status="active")
        email = f"ops-{TAG}@example.sa"
        tenancy.create_user(conn, email, "company-pass-123",
                            role="company_admin", company_id=cid)
    client = TestClient(m.app)
    assert client.post("/company/login", data={
        "email": email, "password": "company-pass-123"},
        follow_redirects=False).status_code == 303
    assert client.get("/api/admin/platform-operations").status_code == 403
    assert client.post(
        "/api/admin/platform-operations/events",
        json={"event_type": "operational_exception"}).status_code == 403


def test_redesign_identity_and_prices_preserved():
    assert "Ultimate redesign" in DESIGN_CSS
    assert "--pd-sand:#D6C48F" in DESIGN_CSS
    assert ".ops-agents" in DESIGN_CSS
    home = TestClient(m.app).get("/")
    assert home.status_code == 200
    for price in ("149", "349", "799"):
        assert price in home.text
    assert "عمليات وكلاء حقيقية، بموافقة بشرية" in home.text
    assert "/agent-workspace" in home.text
