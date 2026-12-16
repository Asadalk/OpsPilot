"""Does a proposed remediation agree with the evidence that was gathered?

A diagnosis may propose restart_service or rollback_deployment, often because the request asked for it. Before such a
proposal goes to policy and approval, this compares it with the tool results already collected. It returns the
conflicts it finds; an empty list means "nothing in the evidence contradicts it". It reads evidence only: it never adds,
changes or runs an action, and policy, approval and verification are untouched. The agent uses a conflict to ask the model
once to reconsider, and withholds the proposal (escalate) if the same conflict stands.

Checks, each justified by failures in v2, held-out and DEV-2 (docs/generalisation-fixes.md):

  target_healthy      the target reports healthy and has no warning or error logs: nothing there to fix.
  predates_release    (rollback) the target's earliest warning or error log is older than its latest deployment, so the
                      release did not start the problem.
  no_earlier_release  (rollback) there is no earlier successful release to go back to.
  rollback_hazard     (rollback) a log line says a migration or schema change was applied or that an older version is
                      incompatible, so going back may fail. General release-engineering vocabulary, not service names.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

from app.agent.schemas import AgentState

MUTATING = {"restart_service", "rollback_deployment"}
SLACK = timedelta(minutes=5)
ROLLBACK_HAZARD = re.compile(
    r"incompatib|backward[- ]compat|cannot (?:be )?rolled? ?back|rollback (?:is )?(?:unsafe|not safe)|dropped column|"
    r"migration \S+ (?:applied|completed|ran)|schema (?:version|change|migration)", re.IGNORECASE)


def _time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _results(state: AgentState, tool: str, service: str | None = None) -> list[dict[str, Any]]:
    return [call.result for call in state.tool_calls
            if call.tool == tool and call.success and call.result
            and (service is None or call.arguments.get("service") == service)]


def action_conflicts(state: AgentState, action_type: str, target: str) -> list[str]:
    if action_type not in MUTATING:
        return []
    health = next(iter(_results(state, "get_service_health", target)), None)
    logs = [row for result in _results(state, "search_logs", target) for row in result.get("logs", [])]
    if health is None and not logs:
        return []  # not inspected: the evidence gate asks for that first; this check has nothing to compare
    conflicts = []
    problem_logs = [row for row in logs if str(row.get("level")) in {"warn", "error"}]
    if health and health.get("state") == "healthy" and not problem_logs:
        conflicts.append(f"{target} reports healthy and has no warning or error logs, so there is nothing to {action_type.split('_')[0]}")
    if action_type == "rollback_deployment":
        deployments = [row for result in _results(state, "get_recent_deployments", target) for row in result.get("deployments", [])]
        dated = sorted(((_time(row.get("deployed_at")), row) for row in deployments), key=lambda pair: pair[0] or datetime.min, reverse=True)
        dated = [(when, row) for when, row in dated if when]
        if deployments and sum(1 for row in deployments if row.get("status") == "success") < 2:
            conflicts.append(f"{target} has no earlier successful release to roll back to")
        if dated and problem_logs:
            latest_time, latest = dated[0]
            onset = min((t for t in (_time(row.get("timestamp")) for row in problem_logs) if t), default=None)
            if onset and latest_time and onset.tzinfo == latest_time.tzinfo and onset < latest_time - SLACK:
                conflicts.append(f"the first warning or error log of {target} ({onset:%H:%M}) is older than its latest release "
                                 f"{latest.get('version')} ({latest_time:%H:%M}), so that release did not start the problem")
        hazard = next((str(row.get("message")) for call in state.tool_calls if call.tool == "search_logs" and call.success and call.result
                       for row in call.result.get("logs", []) if ROLLBACK_HAZARD.search(str(row.get("message", "")))), None)
        if hazard:
            conflicts.append(f"a log line says a rollback may not be safe: \"{hazard[:160]}\"")
    return conflicts
