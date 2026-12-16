"""Evidence planners that wrap a decision provider.

AGENT_MODE selects how evidence is gathered:

  model   the model picks every tool call (the original behaviour).
  fixed   the application runs a fixed evidence sequence for the named service; the model only diagnoses.
  hybrid  the same fixed core checks run first. The model may dig further (a few extra READ tool calls)
          only when that evidence is weak (a tool failed or returned nothing) or conflicting (health and
          logs disagree, or results name a service that is not the one being investigated).

Planners only change which READ tools run and when. They never propose or execute an action: proposals still
come from the model's diagnosis and still pass through policy, approval, execution, and verification.
"""

from __future__ import annotations

import json
from typing import Any

from app.agent.schemas import AgentDecision, AgentState
from app.agent.resolution import Resolution, names_in_text, resolve
from app.agent.scripted import EVIDENCE_TOOLS, target_service

CORE_TOOLS = [*EVIDENCE_TOOLS, "get_incident_history"]
MAX_DIG_CALLS = 3
AGENT_MODES = ("model", "fixed", "hybrid")


def resolve_target(state: AgentState) -> Resolution:
    """The service the request means, from the registered service list (legacy pattern only when the list is empty)."""
    if state.service_catalog:
        return resolve(state.user_request, state.service_catalog)
    legacy = target_service(state.user_request)
    return Resolution(legacy, "named" if legacy else "none", [legacy] if legacy else [])


def escalation_decision(resolution: Resolution) -> AgentDecision:
    if resolution.candidates:
        detail = "it could mean any of: " + ", ".join(resolution.candidates)
    else:
        detail = "no registered service is named or is the only unhealthy one"
    return AgentDecision(action="diagnose", service=None, hypotheses=[],
                         diagnosis=f"The request does not identify one service ({detail}). No evidence was gathered and "
                                   "no remediation is proposed; escalate for a person to say which service is affected.")


class FixedPlanProvider:
    """A fixed evidence sequence for the named service; the model only diagnoses."""

    def __init__(self, inner: Any):
        self.inner = inner
        self.model = getattr(inner, "model", None)
        self.max_wait_seconds = getattr(inner, "max_wait_seconds", 0)

    @property
    def usage_records(self):
        return getattr(self.inner, "usage_records", [])

    @property
    def last_usage(self):
        return getattr(self.inner, "last_usage", None)

    @staticmethod
    def next_core_call(state: AgentState) -> AgentDecision | None:
        service = resolve_target(state).service
        called = {(call.tool, call.arguments.get("service")) for call in state.tool_calls}
        for tool in CORE_TOOLS:
            if service and (tool, service) not in called:
                return AgentDecision(action="call_tool", tool_name=tool, arguments={"service": service}, service=service)
        return None

    async def decide(self, state: AgentState, tool_descriptions: list[dict[str, Any]]) -> AgentDecision:
        resolution = resolve_target(state)
        if resolution.service is None and not state.tool_calls and state.service_catalog:
            return escalation_decision(resolution)  # genuinely ambiguous or unresolved: do not guess
        return self.next_core_call(state) or await self.inner.decide(state, [])


def _has_empty_collection(value: Any) -> bool:
    if isinstance(value, dict):
        return any((isinstance(item, list) and not item) or _has_empty_collection(item) for item in value.values())
    if isinstance(value, list):
        return any(_has_empty_collection(item) for item in value)
    return False


def evidence_is_weak_or_conflicting(state: AgentState) -> str | None:
    """Why the core evidence is not enough, or None when it is consistent and complete."""
    service = resolve_target(state).service
    core = [call for call in state.tool_calls if call.arguments.get("service") == service]
    for call in core:
        if not call.success:
            return f"{call.tool} failed"
        # Incident history is legitimately empty for many services; every other empty result is weak.
        if call.tool != "get_incident_history" and call.result and _has_empty_collection(call.result):
            return f"{call.tool} returned nothing"
    health = next((call.result for call in core if call.tool == "get_service_health" and call.result), None)
    logs = next((call.result for call in core if call.tool == "search_logs" and call.result), None)
    if health and logs:
        has_errors = any(str(item.get("level")) == "error" for item in logs.get("logs", []))
        if health.get("state") == "healthy" and has_errors:
            return "health says healthy but logs show errors"
    text = json.dumps([call.result for call in core if call.success], default=str).lower()
    names = names_in_text(text, state.service_catalog) if state.service_catalog else _service_names(text)
    others = {name for name in names if name != service}
    if others:
        return "results name another service: " + ", ".join(sorted(others))
    return None


def _service_names(text: str) -> list[str]:
    import re
    return re.findall(r"\b([a-z][a-z0-9]*(?:-[a-z0-9]+)*-api)\b", text)


class HybridPlanProvider(FixedPlanProvider):
    """Fixed core checks first; the model digs further only when the evidence is weak or conflicting."""

    async def decide(self, state: AgentState, tool_descriptions: list[dict[str, Any]]) -> AgentDecision:
        service = resolve_target(state).service
        if service is None:
            # No single service can be resolved from the request, so there is no fixed plan: the model plans.
            return await self.inner.decide(state, tool_descriptions)
        core = self.next_core_call(state)
        if core:
            return core
        extra = [call for call in state.tool_calls
                 if (call.tool, call.arguments.get("service")) not in {(tool, service) for tool in CORE_TOOLS}]
        if len(extra) < MAX_DIG_CALLS and evidence_is_weak_or_conflicting(state):
            return await self.inner.decide(state, tool_descriptions)
        return await self.inner.decide(state, [])


def wrap_for_mode(provider: Any, mode: str) -> Any:
    if mode == "model":
        return provider
    if mode == "fixed":
        return FixedPlanProvider(provider)
    if mode == "hybrid":
        return HybridPlanProvider(provider)
    raise ValueError(f"Unsupported AGENT_MODE: {mode} (use one of {', '.join(AGENT_MODES)})")
