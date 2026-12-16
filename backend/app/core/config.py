import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(BACKEND_ROOT / ".env")


def _parse_timeout(value: str) -> int:
    try:
        return max(1, int(value))
    except ValueError:
        return 25


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv(
        "DATABASE_URL",
        "postgresql://opspilot:opspilot@localhost:5433/opspilot",
    )
    # Which model backs the agent and task extraction: "groq", "gemini", or "mock" (offline,
    # deterministic; used for the keyless demo and failure injection).
    llm_provider: str = os.getenv("LLM_PROVIDER", "groq").strip().lower()
    # How evidence is gathered: "model" (the model picks tools), "fixed" (fixed sequence, model only
    # diagnoses) or "hybrid" (fixed core checks, model digs further only if evidence is weak or conflicting).
    agent_mode: str = os.getenv("AGENT_MODE", "model").strip().lower()
    # Retrieval embeddings: "hashed" (default; 128-d hashed bag of words, no model) or "fastembed" (384-d neural
    # model run locally on CPU). The optional reranker rescoring the top candidates is off when empty.
    embedding_provider: str = os.getenv("EMBEDDING_PROVIDER", "hashed").strip().lower()
    embedding_model: str = os.getenv("EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")
    reranker_model: str = os.getenv("RERANKER_MODEL", "").strip()
    # Dense cosine similarity is high even for unrelated text, so a floor is needed to keep "no relevant
    # knowledge" returning nothing (calibrated on the corpus; see docs/retrieval.md).
    dense_min_similarity: float = float(os.getenv("DENSE_MIN_SIMILARITY", "0.52"))
    # US dollars per million tokens, used to compute the cost of a run from provider-reported token counts.
    llm_price_input_per_mtok: float = float(os.getenv("LLM_PRICE_INPUT_PER_MTOK", "0.15"))
    llm_price_output_per_mtok: float = float(os.getenv("LLM_PRICE_OUTPUT_PER_MTOK", "0.60"))
    # Public-demo guards (0 / false = off). Per-process counters; see app/core/ratelimit.py.
    demo_runs_per_hour_per_user: int = int(os.getenv("DEMO_RUNS_PER_HOUR_PER_USER", "0"))
    # Per visitor address, besides per account: demo accounts are public, so one visitor could share them out.
    demo_runs_per_hour_per_ip: int = int(os.getenv("DEMO_RUNS_PER_HOUR_PER_IP", "0"))
    # Behind a reverse proxy the socket address is the proxy's. Only set this when exactly one trusted proxy sits in front
    # (the Azure demo's Caddy): the client address is then the LAST X-Forwarded-For entry, which the proxy itself appended.
    trust_proxy_headers: bool = os.getenv("TRUST_PROXY_HEADERS", "false").strip().lower() in {"1", "true", "yes"}
    # Public demo only: lets an admin restore the seeded simulator state, and resets it on a schedule (0 = no schedule).
    # Off by default; production deployments must leave it off because a reset also clears the audit history.
    demo_reset_enabled: bool = os.getenv("DEMO_RESET_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
    demo_reset_interval_minutes: int = max(0, int(os.getenv("DEMO_RESET_INTERVAL_MINUTES", "60") or 0))
    demo_live_runs_per_day: int = int(os.getenv("DEMO_LIVE_RUNS_PER_DAY", "0"))
    demo_mock_fallback: bool = os.getenv("DEMO_MOCK_FALLBACK", "false").strip().lower() in {"1", "true", "yes"}
    login_attempts_per_10_min: int = int(os.getenv("LOGIN_ATTEMPTS_PER_10_MIN", "0"))
    # Extra browser origins allowed to call the API (comma separated), for example the deployed frontend URL.
    cors_origins: str = os.getenv("CORS_ORIGINS", "")
    mock_llm_mode: str = os.getenv("MOCK_LLM_MODE", "normal").strip().lower()
    groq_api_key: str = os.getenv("GROQ_API_KEY", "")
    groq_model: str = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
    # Client-side pacing to the account's tokens-per-minute limit (Groq free tier: 8000); 0 disables it.
    groq_tokens_per_minute: int = int(os.getenv("GROQ_TOKENS_PER_MINUTE", "8000"))
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    gemini_timeout_seconds: int = _parse_timeout(os.getenv("GEMINI_TIMEOUT_SECONDS", "25"))
    llm_timeout_seconds: int = _parse_timeout(os.getenv("LLM_TIMEOUT_SECONDS", os.getenv("GEMINI_TIMEOUT_SECONDS", "25")))
    tool_timeout_seconds: int = _parse_timeout(os.getenv("TOOL_TIMEOUT_SECONDS", "5"))
    retrieval_timeout_seconds: int = _parse_timeout(os.getenv("RETRIEVAL_TIMEOUT_SECONDS", "5"))
    database_connect_timeout_seconds: int = _parse_timeout(os.getenv("DATABASE_CONNECT_TIMEOUT_SECONDS", "3"))
    database_statement_timeout_ms: int = _parse_timeout(os.getenv("DATABASE_STATEMENT_TIMEOUT_MS", "5000"))
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
    gemini_fallback_models: str = os.getenv("GEMINI_FALLBACK_MODELS", "")
    # "development" allows the built-in dev secret and accounts; anything else refuses them at startup.
    environment: str = os.getenv("ENVIRONMENT", "development")
    # Optional customer TOML (services in scope, integrations, stricter policy); unset = whole simulator.
    customer_config: str = os.getenv("CUSTOMER_CONFIG", "")
    # When set, startup ingests this directory so retrieval never silently runs on an empty index.
    knowledge_dir: str = os.getenv("KNOWLEDGE_DIR", "")
    jwt_secret: str = os.getenv("JWT_SECRET", "ops-pilot-development-secret-change-me")
    jwt_expire_minutes: int = _parse_timeout(os.getenv("JWT_EXPIRE_MINUTES", "60"))
    auth_users_json: str = os.getenv(
        "AUTH_USERS_JSON",
        '{"viewer":{"password":"viewer","role":"viewer"},"operator":{"password":"operator","role":"operator"},"admin":{"password":"admin","role":"admin"}}',
    )


settings = Settings()


DEVELOPMENT_SECRETS = {"ops-pilot-development-secret-change-me", "change-this-development-secret"}


def insecure_settings(config: Settings) -> list[str]:
    """Problems that are acceptable locally but must stop a non-development deployment."""
    import json

    problems = []
    if config.jwt_secret in DEVELOPMENT_SECRETS or len(config.jwt_secret) < 32:
        problems.append("JWT_SECRET is a development default or shorter than 32 characters")
    try:
        users = json.loads(config.auth_users_json)
    except json.JSONDecodeError:
        users = {}
    if any(isinstance(user, dict) and user.get("password") == name for name, user in users.items()):
        problems.append("AUTH_USERS_JSON contains an account whose password equals its username")
    return problems


def check_deployment_settings(config: Settings) -> None:
    if config.environment != "development" and (problems := insecure_settings(config)):
        raise RuntimeError(f"Refusing to start with ENVIRONMENT={config.environment}: " + "; ".join(problems))

