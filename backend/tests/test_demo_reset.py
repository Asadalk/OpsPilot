"""Demo reset: restores the seeded state, is admin-only and demo-only, and leaves the full flow repeatable."""
import asyncio
from pathlib import Path

import psycopg
import pytest

from app.agent.agent import build_agent
from app.agent.scripted import MockDecisionProvider
from app.auth.schemas import UserPrincipal
from app.auth.service import AuthService
from app.core.config import settings
from app.db.database import get_connection, init_db
from app.demo import reset as demo_reset
from app.demo.reset import active_flow, reset_demo_data, run_scheduled_resets, seed_statements
from app.rag.ingest import ingest_directory

OPERATOR = UserPrincipal(username="demo-operator", role="operator")
ADMIN = UserPrincipal(username="demo-admin", role="admin")
# The request the incident page sends for INC-001.
INC_001 = ("Investigate incident INC-001: Elevated order latency. Service: orders-api. Severity: sev2. "
           "Current status: investigating. Review current metrics, logs, and recent deployments. Diagnose from "
           "evidence and propose a safe simulated action only if supported.")
STATE_QUERIES = {
    "services": "SELECT name, environment, repository, current_state, fault FROM services ORDER BY name",
    "incidents": "SELECT i.id, i.title, i.severity, i.status, s.name AS service FROM incidents i JOIN services s ON s.id = i.service_id ORDER BY i.id",
    "deployments": "SELECT s.name AS service, d.version, d.author, d.status FROM deployments d JOIN services s ON s.id = d.service_id ORDER BY s.name, d.version",
    "logs": "SELECT s.name AS service, l.level, l.message, l.trace_id FROM logs l JOIN services s ON s.id = l.service_id ORDER BY s.name, l.message",
    "metrics": "SELECT s.name AS service, m.metric_name, m.value FROM metrics m JOIN services s ON s.id = m.service_id ORDER BY s.name, m.metric_name, m.value",
    "seed audit": "SELECT actor, event_type, entity_type, entity_id, details FROM audit_events WHERE actor = 'simulator-seed' ORDER BY entity_id",
}


@pytest.fixture
def demo_settings():
    saved = {name: getattr(settings, name) for name in ("demo_reset_enabled", "demo_reset_interval_minutes")}
    object.__setattr__(settings, "demo_reset_enabled", True)
    yield
    for name, value in saved.items():
        object.__setattr__(settings, name, value)


def snapshot(url: str) -> dict:
    with get_connection(url) as connection:
        return {name: [dict(row) for row in connection.execute(query).fetchall()] for name, query in STATE_QUERIES.items()}


@pytest.fixture
def fresh_database_state():
    """What a brand-new install holds: migrations applied to an empty scratch database."""
    base = settings.database_url.rsplit("/", 1)[0]
    name = "opspilot_seedcheck_test"
    with psycopg.connect(base + "/postgres", autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
        admin.execute(f'CREATE DATABASE "{name}"')
    init_db(f"{base}/{name}")
    state = snapshot(f"{base}/{name}")
    with psycopg.connect(base + "/postgres", autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
    return state


def dirty_everything(url: str) -> None:
    with get_connection(url) as connection:
        connection.execute("UPDATE services SET current_state = 'healthy', fault = NULL")
        connection.execute("UPDATE incidents SET status = 'resolved'")
        connection.execute("UPDATE deployments SET status = 'rolled_back'")
        connection.execute("DELETE FROM logs WHERE id % 2 = 0")
        connection.execute("INSERT INTO logs (timestamp, service_id, level, message, trace_id) SELECT NOW(), id, 'info', 'visitor noise', 'noise' FROM services")
        connection.execute("INSERT INTO metrics (timestamp, service_id, metric_name, value) SELECT NOW(), id, 'noise', 1 FROM services")


def run_full_flow(url: str, api) -> dict:
    """The visitor's story: investigate INC-001, restart is proposed, admin approves, verification succeeds."""
    agent = build_agent(url, MockDecisionProvider())
    state = asyncio.run(agent.investigate(INC_001, OPERATOR))
    assert state.approval is not None, "the offline agent should propose a fix for INC-001 from a clean state"
    proposal = state.approval.proposal
    assert proposal.action_type == "restart_service" and proposal.target == "orders-api"
    assert proposal.risk_level == "HIGH"
    from app.main import ops_agent

    original = ops_agent.approval_service.repository.database_url
    ops_agent.approval_service.repository.database_url = url
    try:
        headers = {"Authorization": f"Bearer {AuthService().issue_token(ADMIN)}"}
        response = api("POST", f"/approvals/{state.approval.id}/approve", headers=headers, json={"reason": "Reviewed"})
    finally:
        ops_agent.approval_service.repository.database_url = original
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["execution_result"]["verification"]["status"] == "SUCCESS"
    with get_connection(url) as connection:
        assert connection.execute("SELECT status FROM incidents WHERE id = 1").fetchone()["status"] == "resolved"
    return body


@pytest.fixture
def prepared(database_path):
    init_db(database_path)
    ingest_directory(Path(__file__).resolve().parents[2] / "knowledge", database_path)
    yield database_path
    reset_demo_data(database_path, "test-cleanup")


def test_seed_statements_cover_only_seed_data():
    statements = seed_statements()
    assert statements and all(s.split()[0].upper() in {"INSERT", "UPDATE"} for s in statements)
    assert not any("ALTER" in s.upper() or "actions" in s.lower().split("update")[-1][:12] for s in statements)


def test_reset_equals_a_fresh_install(prepared, fresh_database_state):
    dirty_everything(prepared)
    assert snapshot(prepared) != fresh_database_state
    reset_demo_data(prepared, "demo-admin")
    assert snapshot(prepared) == fresh_database_state


def test_reset_clears_runs_approvals_and_history_but_writes_one_audit_event(prepared, api):
    run_full_flow(prepared, api)
    with get_connection(prepared) as connection:
        assert connection.execute("SELECT count(*) AS n FROM agent_runs").fetchone()["n"] > 0
        assert connection.execute("SELECT count(*) AS n FROM approvals").fetchone()["n"] > 0
    reset_demo_data(prepared, "demo-admin")
    with get_connection(prepared) as connection:
        for table in ("agent_runs", "agent_tool_calls", "actions", "approvals", "agent_events"):
            assert connection.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"] == 0, table
        events = connection.execute("SELECT actor, event_type FROM audit_events WHERE actor <> 'simulator-seed'").fetchall()
        assert [(e["actor"], e["event_type"]) for e in events] == [("demo-admin", "demo.reset")]
        # The append-only protection is back on after the reset.
        with pytest.raises(psycopg.errors.RaiseException):
            connection.execute("DELETE FROM audit_events")


def test_audit_and_event_tables_stay_immutable_if_the_reset_fails(prepared, monkeypatch):
    monkeypatch.setattr(demo_reset, "seed_statements", lambda: ["INSERT INTO services (name) VALUES (NULL)"])  # violates NOT NULL
    with pytest.raises(psycopg.Error):
        reset_demo_data(prepared, "demo-admin")
    for refused in ("DELETE FROM audit_events", "TRUNCATE audit_events", "TRUNCATE agent_events"):  # the seed rows are there
        with get_connection(prepared) as connection, pytest.raises(psycopg.errors.RaiseException):
            connection.execute(refused)


def test_a_fresh_visitor_can_do_the_full_flow_again_after_every_reset(prepared, api):
    reset_demo_data(prepared, "demo-admin")
    first = run_full_flow(prepared, api)
    with get_connection(prepared) as connection:  # used up: the UI disables "Start agent investigation" for a resolved incident
        assert connection.execute("SELECT status FROM incidents WHERE id = 1").fetchone()["status"] == "resolved"
    reset_demo_data(prepared, "demo-admin")
    with get_connection(prepared) as connection:
        assert connection.execute("SELECT status FROM incidents WHERE id = 1").fetchone()["status"] == "investigating"
    second = run_full_flow(prepared, api)
    assert first["execution_result"]["verification"]["status"] == second["execution_result"]["verification"]["status"] == "SUCCESS"


def test_endpoint_is_admin_only_and_demo_only(prepared, api, demo_settings):
    def post(user):
        headers = {"Authorization": f"Bearer {AuthService().issue_token(user)}"} if user else {}
        return api("POST", "/demo/reset", headers=headers)

    assert post(None).status_code == 401
    assert post(UserPrincipal(username="demo-viewer", role="viewer")).status_code == 403
    assert post(OPERATOR).status_code == 403
    response = post(ADMIN)
    assert response.status_code == 200 and response.json()["status"] == "reset"
    assert response.json()["incidents"] == 7 and response.json()["services"] == 8
    with get_connection(prepared) as connection:
        assert connection.execute("SELECT count(*) AS n FROM audit_events WHERE event_type = 'demo.reset'").fetchone()["n"] == 1
    object.__setattr__(settings, "demo_reset_enabled", False)
    assert post(ADMIN).status_code == 404  # outside the demo the endpoint does not exist
    mode = api("GET", "/mode").json()
    assert mode["demo_reset"] is False and mode["demo_reset_interval_minutes"] is None


def test_mode_reports_the_schedule(api, demo_settings):
    object.__setattr__(settings, "demo_reset_interval_minutes", 45)
    mode = api("GET", "/mode").json()
    assert mode["demo_reset"] is True and mode["demo_reset_interval_minutes"] == 45


def test_scheduler_resets_when_due_and_waits_for_an_active_flow(prepared, monkeypatch):
    calls = []
    monkeypatch.setattr(demo_reset, "reset_demo_data", lambda url, actor: calls.append(actor) or {})
    busy = {"value": True}
    monkeypatch.setattr(demo_reset, "active_flow", lambda url, now=None: busy["value"])

    async def scenario():
        task = asyncio.create_task(run_scheduled_resets(prepared, interval_minutes=0.0005, poll_seconds=0.02))  # ~30 ms
        await asyncio.sleep(0.3)
        assert calls == []  # due, but a visitor is mid-flow
        busy["value"] = False
        await asyncio.sleep(0.3)
        task.cancel()

    asyncio.run(scenario())
    assert calls and set(calls) == {"system:scheduled-reset"}


def test_active_flow_means_a_recent_pending_approval(prepared):
    agent = build_agent(prepared, MockDecisionProvider())
    reset_demo_data(prepared, "demo-admin")
    assert active_flow(prepared) is False
    state = asyncio.run(agent.investigate(INC_001, OPERATOR))
    assert state.approval is not None and active_flow(prepared) is True
    from datetime import datetime, timedelta, timezone
    assert active_flow(prepared, now=datetime.now(timezone.utc) + timedelta(minutes=11)) is False
