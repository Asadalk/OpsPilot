import asyncio
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from app.agent.planners import CORE_TOOLS, FixedPlanProvider, HybridPlanProvider, wrap_for_mode
from app.agent.schemas import AgentDecision, AgentState, AgentToolCall

TOOLS = [{"name": "search_runbooks"}]


class Inner:
    model = "inner"

    def __init__(self):
        self.seen = []

    async def decide(self, state, tools):
        self.seen.append(tools)
        return AgentDecision(action="diagnose", diagnosis="done")


def _state(request="inventory-api is failing"):
    return AgentState(run_id=uuid4(), user_request=request)


def _add(state, tool, service, result, success=True):
    now = datetime.now(timezone.utc)
    state.tool_calls.append(AgentToolCall(call_index=len(state.tool_calls), tool=tool, arguments={"service": service},
                                          start_time=now, end_time=now, result=result, success=success))


def _complete_core(state, service="inventory-api", health="degraded", logs=None):
    results = {"get_service_health": {"state": health}, "get_metrics": {"metrics": [{"v": 1}]},
               "search_logs": {"logs": logs if logs is not None else [{"level": "warn", "message": "slow"}]},
               "get_recent_deployments": {"deployments": [{"v": 1}]}, "get_incident_history": {"incidents": []}}
    for tool in CORE_TOOLS:
        _add(state, tool, service, results[tool])


def _run(provider, state):
    return asyncio.run(provider.decide(state, TOOLS))


def test_fixed_runs_the_core_sequence_then_diagnoses_without_tools():
    inner = Inner()
    provider, state = FixedPlanProvider(inner), _state()
    for expected in CORE_TOOLS:
        decision = _run(provider, state)
        assert (decision.action, decision.tool_name) == ("call_tool", expected)
        _add(state, expected, "inventory-api", {"x": [1]})
    assert _run(provider, state).action == "diagnose"
    assert inner.seen == [[]]


def test_hybrid_does_not_dig_when_evidence_is_consistent():
    inner = Inner()
    state = _state()
    _complete_core(state)
    _run(HybridPlanProvider(inner), state)
    assert inner.seen == [[]]


@pytest.mark.parametrize("make_state", ["failed_tool", "empty_logs", "healthy_with_errors", "names_other_service"])
def test_hybrid_lets_the_model_dig_when_evidence_is_weak_or_conflicting(make_state):
    inner = Inner()
    state = _state()
    if make_state == "failed_tool":
        _complete_core(state)
        state.tool_calls[1].success = False
    elif make_state == "empty_logs":
        _complete_core(state, logs=[])
    elif make_state == "healthy_with_errors":
        _complete_core(state, health="healthy", logs=[{"level": "error", "message": "boom"}])
    else:
        _complete_core(state, logs=[{"level": "error", "message": "auth-api returned 503"}])
    _run(HybridPlanProvider(inner), state)
    assert inner.seen == [TOOLS]


def test_hybrid_dig_is_bounded():
    inner = Inner()
    state = _state()
    _complete_core(state, logs=[])
    for index in range(3):
        _add(state, "search_runbooks", "inventory-api", {"matches": [index]})
    _run(HybridPlanProvider(inner), state)
    assert inner.seen == [[]]


def test_hybrid_without_a_named_service_lets_the_model_plan():
    inner = Inner()
    _run(HybridPlanProvider(inner), _state("something is wrong"))
    assert inner.seen == [TOOLS]


def test_mode_selection():
    inner = Inner()
    assert wrap_for_mode(inner, "model") is inner
    assert isinstance(wrap_for_mode(inner, "fixed"), FixedPlanProvider)
    assert isinstance(wrap_for_mode(inner, "hybrid"), HybridPlanProvider)
    with pytest.raises(ValueError):
        wrap_for_mode(inner, "bogus")
