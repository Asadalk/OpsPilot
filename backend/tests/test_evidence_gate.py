"""The evidence gate adds READ checks before a diagnosis is accepted; it never touches policy or approval."""
import asyncio
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from app.actions.schemas import ActionProposal
from app.agent.agent import build_agent
from app.agent.schemas import AgentDecision, AgentState, AgentToolCall, Hypothesis
from app.db.database import init_db
from app.rag.ingest import ingest_directory


def _call(tool, service, result):
    now = datetime.now(timezone.utc)
    return AgentToolCall(call_index=0, tool=tool, arguments={"service": service}, start_time=now, end_time=now,
                         result=result, success=True)


def _agent(database_path, provider):
    init_db(database_path)
    ingest_directory(Path(__file__).resolve().parents[2] / "knowledge", database_path)
    return build_agent(database_path, provider)


def _decision(service, action=None):
    proposal = ActionProposal(action_type=action[0], target=action[1], reason="test", evidence=[],
                              risk_level="LOW", status="proposed") if action else None
    return AgentDecision(action="diagnose", service=service, diagnosis="test diagnosis", proposed_action=proposal,
                         hypotheses=[Hypothesis(hypothesis="h", score=0.5)])


class _Idle:
    async def decide(self, *_):
        raise AssertionError("not used")


def test_gate_follows_a_service_named_in_logs(database_path):
    agent = _agent(database_path, _Idle())
    state = AgentState(run_id=uuid4(), user_request="inventory-api is failing", service="inventory-api")
    logs = {"service": "inventory-api", "logs": [{"message": "token validation failed: auth-api returned 503"}]}
    state.tool_calls.append(_call("search_logs", "inventory-api", logs))
    reason, checks = agent._evidence_gate(state, _decision("inventory-api"))
    assert "auth-api" in reason
    assert [tool for tool, _ in checks] == ["get_service_health", "get_metrics", "search_logs"]
    assert all(args == {"service": "auth-api"} for _, args in checks)


def test_gate_ignores_the_request_text_and_unknown_services(database_path):
    agent = _agent(database_path, _Idle())
    state = AgentState(run_id=uuid4(), user_request="also check auth-api please", service="inventory-api")
    logs = {"service": "inventory-api", "logs": [{"message": "call to ghost-api failed"}]}
    state.tool_calls.append(_call("search_logs", "inventory-api", logs))
    assert agent._evidence_gate(state, _decision("inventory-api")) is None


def test_gate_requires_logs_before_a_remediation(database_path):
    agent = _agent(database_path, _Idle())
    state = AgentState(run_id=uuid4(), user_request="x", service="inventory-api")
    state.tool_calls.append(_call("get_recent_deployments", "inventory-api", {"deployments": []}))
    reason, checks = agent._evidence_gate(state, _decision("inventory-api", ("rollback_deployment", "inventory-api")))
    assert checks == [("search_logs", {"service": "inventory-api"})]
    assert agent._evidence_gate(state, _decision("inventory-api")) is None  # no proposal, no requirement


def test_gate_runs_missing_check_then_lets_the_diagnosis_through(database_path):
    class Provider:
        def __init__(self):
            self.calls = 0

        async def decide(self, state, _tools):
            self.calls += 1
            if not state.tool_calls:
                return AgentDecision(action="call_tool", tool_name="get_service_health",
                                     arguments={"service": "inventory-api"}, service="inventory-api",
                                     hypotheses=[Hypothesis(hypothesis="h", score=0.5)])
            return _decision("inventory-api", ("generate_report", "inventory-api"))

    provider = Provider()
    agent = _agent(database_path, provider)
    state = asyncio.run(agent.investigate("inventory-api is failing"))
    assert [call.tool for call in state.tool_calls][:2] == ["get_service_health", "search_logs"]
    assert provider.calls == 3  # tool call, first diagnosis (gated), second diagnosis (accepted)
    assert state.diagnosis and state.status in {"completed", "paused"}


def test_gate_wants_unfiltered_logs_before_a_remediation(database_path):
    agent = _agent(database_path, _Idle())
    state = AgentState(run_id=uuid4(), user_request="x", service="inventory-api")
    filtered = _call("search_logs", "inventory-api", {"service": "inventory-api", "logs": []})
    filtered.arguments["query"] = "cache"
    state.tool_calls.append(filtered)
    _, checks = agent._evidence_gate(state, _decision("inventory-api", ("rollback_deployment", "inventory-api")))
    assert checks == [("search_logs", {"service": "inventory-api"})]


def test_nudge_only_for_a_failed_dependency_without_a_proposal(database_path):
    agent = _agent(database_path, _Idle())
    state = AgentState(run_id=uuid4(), user_request="x", service="inventory-api")
    state.tool_calls.append(_call("get_service_health", "auth-api", {"state": "failed"}))
    assert "auth-api" in agent._remediation_nudge(state, _decision("inventory-api"))
    assert agent._remediation_nudge(state, _decision("inventory-api", ("restart_service", "auth-api"))) is None
    state.tool_calls[0].result = {"state": "healthy"}
    assert agent._remediation_nudge(state, _decision("inventory-api")) is None


def test_empty_filtered_log_search_falls_back_to_unfiltered_logs(database_path):
    class Provider:
        async def decide(self, state, _tools):
            if not state.tool_calls:
                return AgentDecision(action="call_tool", tool_name="search_logs",
                                     arguments={"service": "payments-api", "query": "no-such-text-anywhere"},
                                     service="payments-api", hypotheses=[Hypothesis(hypothesis="h", score=0.5)])
            return _decision("payments-api")

    agent = _agent(database_path, Provider())
    state = asyncio.run(agent.investigate("payments-api is slow"))
    searches = [call for call in state.tool_calls if call.tool == "search_logs"]
    assert [bool(call.arguments.get("query")) for call in searches] == [True, False]
    assert searches[1].result["logs"]
