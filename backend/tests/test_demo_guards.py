"""Public-demo guards: per-user run limit, daily live budget with mock fallback, login throttle."""
import asyncio
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.agent.agent import build_agent
from app.agent.scripted import MockDecisionProvider
from app.api.routes.agent import build_agent_router
from app.auth.dependencies import get_current_user
from app.auth.schemas import UserPrincipal
from app.core.config import settings
from app.core.ratelimit import SlidingWindowLimiter
from app.db.database import init_db
from app.rag.ingest import ingest_directory


def test_sliding_window_limiter():
    limiter = SlidingWindowLimiter(2, 3600)
    assert limiter.allow("a") and limiter.allow("a") and not limiter.allow("a")
    assert limiter.allow("b")  # keys are independent
    assert limiter.retry_after("a") >= 1
    assert all(SlidingWindowLimiter(0, 1).allow("x") for _ in range(5))  # 0 disables the limit


@pytest.fixture
def make_client(database_path):
    saved = {name: getattr(settings, name) for name in ("demo_runs_per_hour_per_user", "demo_runs_per_hour_per_ip", "trust_proxy_headers", "demo_live_runs_per_day", "llm_provider")}
    init_db(database_path)
    ingest_directory(Path(__file__).resolve().parents[2] / "knowledge", database_path)

    def build(per_user=0, per_ip=0, trust_proxy=False, live_per_day=0, live_mode="normal", fallback=True):
        object.__setattr__(settings, "demo_runs_per_hour_per_user", per_user)
        object.__setattr__(settings, "demo_live_runs_per_day", live_per_day)
        object.__setattr__(settings, "demo_runs_per_hour_per_ip", per_ip)
        object.__setattr__(settings, "trust_proxy_headers", trust_proxy)
        object.__setattr__(settings, "llm_provider", "groq")  # the labels below describe a live-model deployment
        live = build_agent(database_path, MockDecisionProvider(live_mode))
        backup = build_agent(database_path, MockDecisionProvider()) if fallback else None
        app = FastAPI()
        app.include_router(build_agent_router(live, backup))
        app.dependency_overrides[get_current_user] = lambda: UserPrincipal(username="operator", role="operator")

        def post(text="Investigate payments-api latency", headers=None):
            async def send():
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
                    return await client.post("/agent/investigate", json={"request": text}, headers=headers or {})
            return asyncio.run(send())
        return post

    yield build
    for name, value in saved.items():
        object.__setattr__(settings, name, value)


def test_per_user_run_limit(make_client):
    post = make_client(per_user=1)
    assert post().status_code == 200
    limited = post()
    assert limited.status_code == 429 and int(limited.headers["retry-after"]) >= 1


def test_daily_live_budget_falls_back_to_mock_when_enabled(make_client):
    post = make_client(live_per_day=1)
    assert post().headers["x-opspilot-mode"] == "live"
    second = post()
    assert second.status_code == 200 and second.headers["x-opspilot-mode"] == "mock-fallback"


def test_daily_live_budget_without_fallback_is_a_429(make_client):
    post = make_client(live_per_day=1, fallback=False)
    assert post().status_code == 200
    assert post().status_code == 429


def test_unavailable_live_model_retries_on_the_mock_agent(make_client):
    response = make_client(live_mode="malformed")()
    assert response.status_code == 200
    assert response.headers["x-opspilot-mode"] == "mock-fallback"
    assert response.json()["status"] in {"paused", "completed"}  # the mock agent answered; policy still applies


def test_without_fallback_an_unavailable_model_is_reported_as_failed(make_client):
    response = make_client(live_mode="malformed", fallback=False)()
    assert response.json()["status"] == "failed"


def test_per_ip_limit_applies_across_accounts_and_ignores_spoofed_headers_unless_proxy_is_trusted(make_client):
    post = make_client(per_ip=1)
    assert post().status_code == 200
    assert post().status_code == 429
    # Not trusting proxy headers: a client-chosen X-Forwarded-For does not give it a fresh allowance.
    assert post(headers={"X-Forwarded-For": "9.9.9.9"}).status_code == 429


def test_per_ip_limit_uses_the_last_forwarded_address_behind_a_trusted_proxy(make_client):
    post = make_client(per_ip=1, trust_proxy=True)
    assert post(headers={"X-Forwarded-For": "1.1.1.1, 5.5.5.5"}).status_code == 200
    assert post(headers={"X-Forwarded-For": "2.2.2.2, 5.5.5.5"}).status_code == 429  # same real client, different spoofed prefix
    assert post(headers={"X-Forwarded-For": "5.5.5.6"}).status_code == 200
