from fastapi import APIRouter, HTTPException, Request, Response

from app.agent.agent import OpsAgent
from app.agent.schemas import AgentState, InvestigationRequest
from app.auth.dependencies import get_current_user
from app.auth.schemas import UserPrincipal
from fastapi import Depends
from uuid import UUID

from app.agent.events import AgentRunTrace
from app.core.config import settings
from app.core.ratelimit import SlidingWindowLimiter, client_ip
from app.db.agent_events import AgentEventRepository

# Failure categories that mean "the live model could not answer" (not a decision the agent made).
MODEL_UNAVAILABLE = {"llm_failure", "llm_timeout", "malformed_model_response"}


def build_agent_router(agent: OpsAgent, fallback_agent: OpsAgent | None = None) -> APIRouter:
    """`fallback_agent` (an agent on the offline mock provider) is used when DEMO_MOCK_FALLBACK is on and the
    live model is over its daily budget or cannot answer. It uses the same tools, policy, approval and
    verification as the live agent; only the decision provider differs."""
    route = APIRouter(prefix="/agent")
    per_user = SlidingWindowLimiter(settings.demo_runs_per_hour_per_user, 3600)
    per_ip = SlidingWindowLimiter(settings.demo_runs_per_hour_per_ip, 3600)
    live_daily = SlidingWindowLimiter(settings.demo_live_runs_per_day, 86400)
    event_repository = AgentEventRepository(agent.repository.database_url)

    @route.get("/runs/{run_id}/events")
    async def get_run_events(run_id: UUID, principal: UserPrincipal = Depends(get_current_user)) -> AgentRunTrace:
        trace = event_repository.for_run(run_id, principal)
        if trace is None:
            raise HTTPException(status_code=404, detail="Agent run not found")
        return trace

    @route.get("/runs")
    async def list_runs(limit: int = 100, principal: UserPrincipal = Depends(get_current_user)):
        if limit < 1 or limit > 100:
            raise HTTPException(status_code=422, detail="limit must be between 1 and 100")
        return event_repository.list_runs(principal, limit)

    @route.post("/investigate", response_model=AgentState)
    async def investigate(payload: InvestigationRequest, response: Response, request: Request,
                          principal: UserPrincipal = Depends(get_current_user)) -> AgentState:
        if not per_user.allow(principal.username):
            raise HTTPException(status_code=429, detail="Run limit reached for this account; try again later.",
                                headers={"Retry-After": str(per_user.retry_after(principal.username))})
        visitor = client_ip(request)
        if not per_ip.allow(visitor):
            raise HTTPException(status_code=429, detail="Run limit reached for this network address; try again later.",
                                headers={"Retry-After": str(per_ip.retry_after(visitor))})
        use_live = live_daily.allow("live")
        if not use_live and fallback_agent is None:
            raise HTTPException(status_code=429, detail="The daily budget for live model runs is used up.",
                                headers={"Retry-After": str(live_daily.retry_after("live"))})
        chosen = agent if use_live else fallback_agent
        offline = settings.llm_provider == "mock"
        response.headers["X-OpsPilot-Mode"] = "mock" if offline else ("live" if use_live else "mock-fallback")
        try:
            state = await chosen.investigate(payload.request, principal)
            failures = {failure.category for failure in state.failure_states if not failure.resolved}
            if use_live and fallback_agent is not None and state.status == "failed" and failures & MODEL_UNAVAILABLE:
                # The failed live run stays in the history as it happened; the retry is a separate, labelled run.
                state = await fallback_agent.investigate(payload.request, principal)
                response.headers["X-OpsPilot-Mode"] = "mock-fallback"
            return state
        except Exception as exc:
            raise HTTPException(status_code=500, detail="Investigation failed") from exc

    return route
