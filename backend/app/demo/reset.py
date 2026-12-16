"""Restore the public demo to its seeded state.

Only for the disposable public demo (DEMO_RESET_ENABLED=true). It replaces the simulator tables
(services, incidents, deployments, logs, metrics) and the agent history (runs, tool calls, actions,
approvals, agent events, audit events) with what a freshly migrated database holds.

The audit and agent-event tables are append-only by design: row triggers refuse UPDATE/DELETE and a
statement trigger refuses TRUNCATE. A reset has to bypass exactly those triggers, inside one
transaction, and only on this code path. Production deployments leave DEMO_RESET_ENABLED off, so the
endpoint answers 404 and the scheduler never starts. Every reset leaves one `demo.reset` audit event.

The seed is not duplicated here: the data statements are read back out of the migration files, so a
reset and a fresh install cannot drift apart (a test compares the two).
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

from app.audit.repository import append_audit_event
from app.db.database import MIGRATIONS_DIR, get_connection

log = logging.getLogger("uvicorn.error")

# Everything a visitor can change. Order does not matter: one TRUNCATE ... CASCADE clears the set.
RESET_TABLES = ("services", "agent_runs", "agent_tool_calls", "actions", "approvals", "agent_events", "audit_events")
IMMUTABLE_TABLES = ("audit_events", "agent_events")
# Only these statements are seed data; schema changes and one-off migration fix-ups are skipped.
_SEED_STATEMENT = re.compile(
    r"^(INSERT INTO (services|incidents|deployments|logs|metrics|audit_events)\b|UPDATE services\b)", re.IGNORECASE
)
# A reset must not cut a visitor off between "request the fix" and "approve it".
ACTIVE_FLOW_GRACE = timedelta(minutes=10)


def split_sql(text: str) -> list[str]:
    """Split a SQL script into statements, ignoring `--` comments and `;` inside quoted strings."""
    statements, current, quoted, i = [], [], False, 0
    while i < len(text):
        char = text[i]
        if quoted:
            current.append(char)
            quoted = char != "'"  # a doubled '' re-opens the string on the next character
        elif char == "'":
            current.append(char)
            quoted = True
        elif text.startswith("--", i):
            i = text.find("\n", i) if "\n" in text[i:] else len(text)
            continue
        elif char == ";":
            statements.append("".join(current).strip())
            current = []
        else:
            current.append(char)
        i += 1
    statements.append("".join(current).strip())
    return [s for s in statements if s]


def seed_statements() -> list[str]:
    statements: list[str] = []
    for migration in sorted(MIGRATIONS_DIR.glob("*.sql")):
        statements += [s for s in split_sql(migration.read_text(encoding="utf-8")) if _SEED_STATEMENT.match(s)]
    return statements


def reset_demo_data(database_url: str, actor: str) -> dict[str, int]:
    """Restore the seeded demo state in one transaction; returns what was restored."""
    with get_connection(database_url) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(hashtext('opspilot-demo-reset'))")
        for table in IMMUTABLE_TABLES:
            connection.execute(f"ALTER TABLE {table} DISABLE TRIGGER USER")
        try:
            connection.execute(f"TRUNCATE {', '.join(RESET_TABLES)} RESTART IDENTITY CASCADE")
        finally:
            for table in IMMUTABLE_TABLES:
                connection.execute(f"ALTER TABLE {table} ENABLE TRIGGER USER")
        for statement in seed_statements():
            connection.execute(statement)
        counts = {
            "services": connection.execute("SELECT count(*) AS n FROM services").fetchone()["n"],
            "incidents": connection.execute("SELECT count(*) AS n FROM incidents").fetchone()["n"],
        }
        append_audit_event(connection, actor=actor, event_type="demo.reset", entity_type="demo",
                           reason="Demo data restored to the seeded state.", result={"status": "reset"}, details=counts)
    return counts


def active_flow(database_url: str, now: datetime | None = None) -> bool:
    """True while someone has asked for a fix and a decision is still pending and recent."""
    cutoff = (now or datetime.now(timezone.utc)) - ACTIVE_FLOW_GRACE
    with get_connection(database_url) as connection:
        row = connection.execute(
            "SELECT 1 FROM approvals WHERE decision = 'pending' AND requested_at > %s LIMIT 1", (cutoff,)
        ).fetchone()
    return row is not None


async def run_scheduled_resets(database_url: str, interval_minutes: int, poll_seconds: float = 30.0) -> None:
    """Reset every `interval_minutes`; a due reset waits while a visitor is mid-flow (at most one grace period)."""
    interval = timedelta(minutes=interval_minutes)
    due = datetime.now(timezone.utc) + interval
    while True:
        await asyncio.sleep(poll_seconds)
        now = datetime.now(timezone.utc)
        if now < due:
            continue
        try:
            if await asyncio.to_thread(active_flow, database_url, now):
                continue
            await asyncio.to_thread(reset_demo_data, database_url, "system:scheduled-reset")
            log.info("Demo data reset on schedule")
        except Exception:  # never let a failed reset stop the schedule
            log.exception("Scheduled demo reset failed; will retry next interval")
        due = datetime.now(timezone.utc) + interval
