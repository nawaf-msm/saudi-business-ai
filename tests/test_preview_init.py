"""Preview 500 / function-init timeout regression tests.

Importing the app and ASGI startup must not touch the database;
schema init is lazy, once per process/database, batched, and a
database already at the current schema version cold-starts with a
single lookup. Approved prices must survive every path.
"""
import os
import threading

os.environ.setdefault("ADMIN_EMAIL", "a@b.sa")
os.environ.setdefault("ADMIN_PASSWORD", "test-pass")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app as m  # noqa: E402
import payments  # noqa: E402
import platform_features  # noqa: E402
import tenancy  # noqa: E402


@pytest.fixture()
def fresh_db(tmp_path):
    original = m.DB_PATH
    m.DB_PATH = tmp_path / "preview-init.db"
    _clear_caches()
    yield m.DB_PATH
    m.DB_PATH = original
    _clear_caches()


def _clear_caches():
    m._DB_READY_KEYS.clear()
    m._CONSULTATION_READY_KEYS.clear()
    tenancy._READY_KEYS.clear()
    payments._READY_KEYS.clear()
    platform_features._READY_KEYS.clear()


def _prices():
    with m.db() as conn:
        rows = conn.execute(
            "SELECT code, price_monthly_sar, price_annual_sar, is_active "
            "FROM subscription_plans WHERE code IN "
            "('starter', 'business', 'enterprise')").fetchall()
    return {dict(r)["code"]: dict(r) for r in rows}


def test_startup_does_not_touch_database(fresh_db):
    # Entering the TestClient context runs ASGI startup; the DB file
    # must not even be created until a DB-backed request arrives.
    with TestClient(m.app) as client:
        assert not fresh_db.exists()
        assert client.get("/robots.txt").status_code == 200
        assert not fresh_db.exists()
        # First DB-backed request lazily initializes and succeeds.
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["database"] == "ok"
        assert fresh_db.exists()


def test_init_is_once_per_process_and_prices_preserved(fresh_db):
    statements = []
    original_execute = m.Conn.execute
    original_script = m.Conn.execute_script

    def counting_execute(self, q, params=()):
        statements.append(q)
        return original_execute(self, q, params)

    def counting_script(self, stmts):
        statements.extend(stmts)
        return original_script(self, stmts)

    m.Conn.execute = counting_execute
    m.Conn.execute_script = counting_script
    try:
        m.init_db()
        first = len(statements)
        assert first > 0
        statements.clear()
        m.init_db()
        m.ensure_db_initialized()
        with m.db() as conn:
            # Route handlers call this on nearly every request; it
            # must be a cache hit, not ~100 DDL/seed statements.
            tenancy.init_tenancy(conn)
            payments.init_payments(conn)
            platform_features.init_platform_features(conn)
        assert statements == []
    finally:
        m.Conn.execute = original_execute
        m.Conn.execute_script = original_script

    prices = _prices()
    assert prices["starter"]["price_monthly_sar"] == 149
    assert prices["starter"]["price_annual_sar"] == 1490
    assert prices["business"]["price_monthly_sar"] == 349
    assert prices["business"]["price_annual_sar"] == 3490
    assert prices["enterprise"]["price_monthly_sar"] == 799
    assert prices["enterprise"]["price_annual_sar"] == 7990
    assert all(p["is_active"] for p in prices.values())


def test_cold_start_with_current_schema_is_one_lookup(fresh_db):
    m.init_db()
    _clear_caches()  # simulate a fresh serverless process
    statements = []
    original_execute = m.Conn.execute

    def counting_execute(self, q, params=()):
        statements.append(q)
        return original_execute(self, q, params)

    m.Conn.execute = counting_execute
    try:
        m.init_db()
    finally:
        m.Conn.execute = original_execute
    assert len(statements) == 1
    assert "schema_meta" in statements[0]
    assert _prices()["business"]["price_monthly_sar"] == 349


def test_force_init_is_idempotent(fresh_db):
    m.init_db()
    m.init_db(force=True)
    m.init_db(force=True)
    with m.db() as conn:
        assert conn.execute(
            "SELECT COUNT(*) AS c FROM cities").fetchone()["c"] == 22
        assert conn.execute(
            "SELECT COUNT(*) AS c FROM specialties").fetchone()["c"] == 8
        assert conn.execute(
            "SELECT COUNT(*) AS c FROM subscription_plans "
            "WHERE code = 'business'").fetchone()["c"] == 1


def test_concurrent_first_requests_initialize_once(fresh_db):
    errors = []

    def worker():
        try:
            with m.db() as conn:
                conn.execute("SELECT COUNT(*) AS c FROM leads").fetchone()
        except Exception as exc:  # pragma: no cover - failure path
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert _prices()["starter"]["price_monthly_sar"] == 149
