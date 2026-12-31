import os
import uuid

os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")
os.environ["AI_PROVIDER"] = "fallback"
os.environ["EXTERNAL_AI_ENABLED"] = "false"

from fastapi.testclient import TestClient
import pytest

import app as m
import tenancy

TAG = uuid.uuid4().hex[:8]


@pytest.fixture(autouse=True)
def isolated_db(tmp_path):
    original = m.DB_PATH
    m.DB_PATH = tmp_path / "operations.db"
    m._RATE_BUCKETS.clear()
    m.init_db()
    yield
    m.DB_PATH = original


def make_company(name):
    with m.db() as conn:
        cid = tenancy.create_company(
            conn, f"{name}-{TAG}", status="active",
            subscription_status="active")
        tenancy.set_company_specialties(conn, cid, ["technical-support"])
        tenancy.set_company_cities(conn, cid, ["riyadh"])
        email = f"{name.lower()}-{TAG}@example.sa"
        tenancy.create_user(
            conn, email, "company-pass-123",
            role="company_admin", company_id=cid)
    client = TestClient(m.app)
    assert client.post(
        "/company/login",
        data={"email": email, "password": "company-pass-123"},
        follow_redirects=False).status_code == 303
    return client


def test_knowledge_is_owner_scoped_cited_and_deletable():
    owner = make_company("KnowledgeOwner")
    other = make_company("KnowledgeOther")
    created = owner.post("/api/agent/knowledge", json={
        "title": "Riyadh fiber standard",
        "body": "Fiber network installations in Riyadh require site survey evidence.",
        "source_url": "https://example.sa/fiber-standard",
        "tags": ["fiber", "riyadh"],
    })
    assert created.status_code == 201, created.text
    knowledge_id = created.json()["id"]
    assert owner.get("/api/agent/knowledge?q=fiber").json()["knowledge"]
    assert other.get("/api/agent/knowledge?q=fiber").json()["knowledge"] == []
    assert other.delete(f"/api/agent/knowledge/{knowledge_id}").status_code == 404
    assert owner.post("/api/agent/knowledge", json={
        "title": "Bad source", "body": "This source URL must be rejected.",
        "source_url": "javascript:alert(1)", "tags": [],
    }).status_code == 422

    task = owner.post("/api/agent/tasks", json={
        "title": "Fiber request",
        "request_text": "Install fiber network in Riyadh within 14 days.",
        "language": "en", "idempotency_key": "knowledge-task-01",
    })
    assert task.status_code == 201, task.text
    citations = task.json()["context"]["knowledge_citations"]
    assert citations[0]["knowledge_id"] == knowledge_id
    assert citations[0]["source_url"] == "https://example.sa/fiber-standard"
    assert task.json()["context"]["agent_version"]
    assert owner.delete(f"/api/agent/knowledge/{knowledge_id}").status_code == 200
    assert owner.get("/api/agent/knowledge").json()["knowledge"] == []


def test_operations_metrics_filters_queue_and_unknown_cost():
    owner = make_company("OperationsOwner")
    created = owner.post("/api/agent/tasks", json={
        "title": "CCTV request",
        "request_text": "Install 12 CCTV cameras in Riyadh within 14 days.",
        "language": "en", "idempotency_key": "operations-task-01",
    })
    assert created.status_code == 201, created.text
    assert owner.get("/api/admin/agent-operations").status_code == 403

    admin = TestClient(m.app)
    assert admin.post("/login", data={
        "email": "a@b.sa", "password": "test-pass"},
        follow_redirects=False).status_code in (200, 303)
    response = admin.get(
        "/api/admin/agent-operations",
        params={"status": "awaiting_approval", "owner_type": "company",
                "agent": "provider_matching"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["metrics"]["total_tasks"] == 1
    assert data["metrics"]["completion_rate"] == 0
    assert data["metrics"]["token_usage"] is None
    assert data["metrics"]["estimated_ai_cost_sar"] is None
    assert data["pending_approvals"] == 1
    assert data["approval_queue"][0]["task_id"] == created.json()["id"]
    assert "request_text" not in data["approval_queue"][0]
    empty = admin.get("/api/admin/agent-operations",
                      params={"status": "failed"}).json()
    assert empty["metrics"]["total_tasks"] == 0
    assert empty["metrics"]["failure_rate"] is None


def test_workspace_exposes_knowledge_and_task_controls():
    owner = make_company("WorkspaceOwner")
    page = owner.get("/agent-workspace?lang=en")
    assert page.status_code == 200
    assert "Knowledge memory" in page.text
    assert "clarifyTask" in page.text
    assert "cancelTask" in page.text
    assert "Plan, matches & sources" in page.text
