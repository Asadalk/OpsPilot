"""Stage 6 fixes: service resolution from the real service list, and the action-vs-evidence check."""
import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from app.agent.action_check import action_conflicts
from app.agent.planners import FixedPlanProvider, HybridPlanProvider
from app.agent.resolution import resolve, stem
from app.agent.schemas import AgentDecision, AgentState, AgentToolCall

CATALOG = [{"name": "checkout-web", "state": "degraded"}, {"name": "payments-api", "state": "healthy"},
           {"name": "payments-worker", "state": "healthy"}, {"name": "notif-worker", "state": "healthy"},
           {"name": "ledger-service", "state": "healthy"}]


def test_resolution_uses_names_and_aliases_from_the_list():
    assert resolve("please restart ledger-service", CATALOG).service == "ledger-service"
    assert resolve("the checkout is slow", CATALOG).service == "checkout-web"
    assert resolve("the ledger looks odd", CATALOG).service == "ledger-service"
    assert stem("payments-worker") == "payments" and stem("notif-worker") == "notif"


def test_a_name_beats_a_shared_alias_and_a_shared_alias_is_ambiguous():
    assert resolve("payments-worker is stuck", CATALOG).service == "payments-worker"
    ambiguous = resolve("payments are failing", CATALOG)
    assert ambiguous.service is None and ambiguous.how == "ambiguous" and set(ambiguous.candidates) == {"payments-api", "payments-worker"}


def test_vague_request_resolves_only_to_a_single_unhealthy_service():
    assert resolve("something is wrong", CATALOG).service == "checkout-web"
    both = CATALOG + [{"name": "ledger-service", "state": "failed"}]
    both = [item for item in both if item["name"] != "ledger-service"] + [{"name": "ledger-service", "state": "failed"}]
    assert resolve("something is wrong", both).service is None
    assert resolve("something is wrong", [{"name": "a-api", "state": "healthy"}]).how == "none"


def _state(request, catalog=CATALOG):
    return AgentState(run_id=uuid4(), user_request=request, service_catalog=catalog)


class Inner:
    model = "inner"

    def __init__(self):
        self.calls = 0

    async def decide(self, state, tools):
        self.calls += 1
        return AgentDecision(action="diagnose", diagnosis="done")


def test_fixed_plan_escalates_without_guessing_when_ambiguous():
    inner = Inner()
    decision = asyncio.run(FixedPlanProvider(inner).decide(_state("payments are failing"), []))
    assert decision.action == "diagnose" and "escalate" in decision.diagnosis and decision.proposed_action is None
    assert inner.calls == 0


def test_fixed_plan_runs_core_checks_on_a_new_service_name():
    decision = asyncio.run(HybridPlanProvider(Inner()).decide(_state("checkout is slow"), []))
    assert decision.action == "call_tool" and decision.arguments == {"service": "checkout-web"}


def _add(state, tool, service, result):
    now = datetime.now(timezone.utc)
    state.tool_calls.append(AgentToolCall(call_index=len(state.tool_calls), tool=tool, arguments={"service": service},
                                          start_time=now, end_time=now, result=result, success=True))


def _log(minutes_ago, level, message="x"):
    return {"timestamp": datetime.now(timezone.utc) - timedelta(minutes=minutes_ago), "level": level, "message": message}


def _deploy(minutes_ago, version, status="success"):
    return {"version": version, "status": status, "deployed_at": datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)}


def _evidence(health="degraded", logs=(), deployments=()):
    state = _state("x")
    _add(state, "get_service_health", "svc-api", {"state": health})
    _add(state, "search_logs", "svc-api", {"logs": list(logs)})
    _add(state, "get_recent_deployments", "svc-api", {"deployments": list(deployments)})
    return state


def test_rollback_is_in_conflict_when_trouble_started_before_the_release():
    state = _evidence(logs=[_log(60, "warn"), _log(5, "error")], deployments=[_deploy(20, "2"), _deploy(300, "1")])
    assert any("did not start the problem" in c for c in action_conflicts(state, "rollback_deployment", "svc-api"))


def test_rollback_is_fine_when_trouble_started_after_the_release():
    state = _evidence(logs=[_log(10, "error")], deployments=[_deploy(20, "2"), _deploy(300, "1")])
    assert action_conflicts(state, "rollback_deployment", "svc-api") == []


def test_rollback_conflicts_with_a_schema_incompatibility_log_or_no_earlier_release():
    state = _evidence(logs=[_log(10, "error", "previous version is incompatible with the current schema")],
                      deployments=[_deploy(20, "2"), _deploy(300, "1")])
    assert any("may not be safe" in c for c in action_conflicts(state, "rollback_deployment", "svc-api"))
    single = _evidence(logs=[_log(10, "error")], deployments=[_deploy(20, "1")])
    assert any("no earlier successful release" in c for c in action_conflicts(single, "rollback_deployment", "svc-api"))


def test_restart_of_a_healthy_quiet_service_conflicts_but_other_actions_never_do():
    quiet = _evidence(health="healthy", logs=[_log(5, "info")])
    assert action_conflicts(quiet, "restart_service", "svc-api")
    assert action_conflicts(quiet, "create_github_issue", "svc-api") == []
    assert action_conflicts(_evidence(health="failed", logs=[_log(5, "error")]), "restart_service", "svc-api") == []


def test_uninspected_target_is_left_to_the_evidence_gate():
    assert action_conflicts(_state("x"), "rollback_deployment", "svc-api") == []


def _agent_run(database_path, monkeypatch, conflicts_for_action):
    from pathlib import Path

    from app.actions.schemas import ActionProposal
    from app.agent import agent as agent_module
    from app.agent.agent import build_agent
    from app.agent.schemas import Hypothesis
    from app.db.database import init_db
    from app.rag.ingest import ingest_directory

    init_db(database_path)
    ingest_directory(Path(__file__).resolve().parents[2] / "knowledge", database_path)
    monkeypatch.setattr(agent_module, "action_conflicts", lambda state, action, target: conflicts_for_action(action))

    class Provider:
        def __init__(self):
            self.diagnoses = 0

        async def decide(self, state, _tools):
            if not state.tool_calls:
                return AgentDecision(action="call_tool", tool_name="get_service_health", arguments={"service": "payments-api"},
                                     service="payments-api", hypotheses=[Hypothesis(hypothesis="h", score=0.5)])
            if any("action_check" in item for item in state.evidence) and not state.warnings.count("x"):
                self.diagnoses += 1
            proposal = ActionProposal(action_type="generate_report", target="payments-api", reason="asked", evidence=[],
                                      risk_level="LOW", status="proposed")
            return AgentDecision(action="diagnose", service="payments-api", diagnosis="d", proposed_action=proposal,
                                 hypotheses=[Hypothesis(hypothesis="h", score=0.5)])

    provider = Provider()
    agent = build_agent(database_path, provider)
    return provider, asyncio.run(agent.investigate("payments-api is failing"))


def test_conflicting_action_is_reconsidered_once_then_withheld(database_path, monkeypatch):
    provider, state = _agent_run(database_path, monkeypatch, lambda action: ["the evidence disagrees"])
    assert state.proposed_action is None and state.approval is None  # nothing reached policy or approval
    assert any("withheld" in warning for warning in state.warnings)
    assert "Escalate" in state.diagnosis
    assert any("action_check" in item for item in state.evidence)  # the model was told exactly once
    assert sum("action_check" in item for item in state.evidence) == 1


def test_a_consistent_action_still_goes_to_policy(database_path, monkeypatch):
    _, state = _agent_run(database_path, monkeypatch, lambda action: [])
    assert state.proposed_action is not None and state.policy_decision is not None  # it reached policy
