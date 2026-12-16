from contextlib import asynccontextmanager
import asyncio
import logging
import json
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes.tasks import build_task_router
from app.api.routes.simulator import build_simulator_router, build_incidents_router
from app.api.routes.agent import build_agent_router
from app.api.routes.auth import router as auth_router
from app.api.routes.approvals import build_approval_router
from app.api.routes.audit import build_audit_router
from app.agent.agent import build_agent
from app.agent.provider import build_decision_provider
from app.core.config import check_deployment_settings, settings
from app.auth.dependencies import get_current_user
from app.auth.schemas import UserPrincipal
from app.core.customer import load_customer_config
from app.db.database import init_db
from app.demo.reset import reset_demo_data, run_scheduled_resets
from app.db.repositories import TaskRepository
from app.db.simulator import SimulatorRepository
from app.rag.ingest import ingest_directory
from app.audit.repository import AuditRepository
from app.services.simulator import SimulatorService
from app.services.tasks import TaskService

task_service = TaskService(TaskRepository(settings.database_url))
simulator_service = SimulatorService(SimulatorRepository(settings.database_url))
customer = load_customer_config(settings.customer_config)
ops_agent = build_agent(settings.database_url, build_decision_provider(), customer)
fallback_agent = None
if settings.demo_mock_fallback and settings.llm_provider != "mock":
    from app.agent.scripted import MockDecisionProvider

    fallback_agent = build_agent(settings.database_url, MockDecisionProvider(), customer)


@asynccontextmanager
async def lifespan(_: FastAPI):
    check_deployment_settings(settings)
    init_db(settings.database_url)
    if settings.knowledge_dir:
        count = ingest_directory(Path(settings.knowledge_dir), settings.database_url)
        logging.getLogger("uvicorn.error").info("Ingested %d knowledge documents from %s", count, settings.knowledge_dir)
    reset_task = None
    if settings.demo_reset_enabled and settings.demo_reset_interval_minutes > 0:
        reset_task = asyncio.create_task(run_scheduled_resets(settings.database_url, settings.demo_reset_interval_minutes))
    try:
        yield
    finally:
        if reset_task:
            reset_task.cancel()


app = FastAPI(title="Ops Pilot API", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000",
                   *[origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()]],
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "ops-pilot-api"}


@app.get("/mode")
async def mode() -> dict[str, object]:
    """What the UI shows in its banner: which model backs runs and which demo limits are on."""
    return {"llm_provider": settings.llm_provider, "agent_mode": settings.agent_mode,
            "mock_fallback": fallback_agent is not None, "environment": settings.environment,
            "runs_per_hour_per_user": settings.demo_runs_per_hour_per_user or None,
            "live_runs_per_day": settings.demo_live_runs_per_day or None,
            "demo_reset": settings.demo_reset_enabled,
            "demo_reset_interval_minutes": (settings.demo_reset_interval_minutes or None) if settings.demo_reset_enabled else None}


@app.post("/demo/reset")
async def reset_demo(principal: UserPrincipal = Depends(get_current_user)) -> dict[str, object]:
    """Admin only, and only where DEMO_RESET_ENABLED is set: restore the seeded simulator state."""
    if not settings.demo_reset_enabled:
        raise HTTPException(status_code=404, detail="Not found")
    if principal.role != "admin":
        raise HTTPException(status_code=403, detail="Only an admin can reset the demo data")
    counts = await asyncio.to_thread(reset_demo_data, settings.database_url, principal.username)
    return {"status": "reset", **counts}


@app.get("/customer")
async def read_customer() -> dict[str, object]:
    # name is null when no CUSTOMER_CONFIG is set (the whole simulator is in scope).
    return {"name": customer.name if settings.customer_config else None, "managed_services": sorted(customer.managed_services or []) or None,
            "github_enabled": customer.github_enabled,
            "production_restart_requires_approval": customer.production_restart_requires_approval}


@app.get("/")
async def read_root() -> dict[str, str]:
    return {"message": "Ops Pilot API is running", "health": "/health"}


app.include_router(build_task_router(task_service))
app.include_router(build_simulator_router(simulator_service))
app.include_router(build_incidents_router(simulator_service))
app.include_router(build_agent_router(ops_agent, fallback_agent))
app.include_router(auth_router)
app.include_router(build_approval_router(ops_agent.approval_service))
app.include_router(build_audit_router(AuditRepository(settings.database_url)))


BENCHMARKS_DIR = Path(__file__).resolve().parents[1] / "benchmarks" / "opsbench"


@app.get("/evaluation/latest")
async def latest_evaluation():
    """Serve the checked-in evaluation artifacts; nothing here is computed on request."""
    from fastapi import HTTPException

    def read(path: Path):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=503, detail=f"Evaluation artifact is unreadable: {path.name}") from exc

    component_study = read(BENCHMARKS_DIR / "v1" / "results" / "phase20-ablation.json")
    opsbench = read(BENCHMARKS_DIR / "v2" / "results" / "summary.json")
    if component_study is None and opsbench is None:
        raise HTTPException(status_code=503, detail="No recorded evaluation artifact is available")
    return {"opsbench": opsbench, "component_study": component_study}
