# Deployment

OpsPilot runs locally with Docker Compose. It has three services, and no worker or queue is needed (ADR-0007).

| Service | Image | Port | Health |
|---|---|---|---|
| `postgres` | `pgvector/pgvector:pg16` | 5433 → 5432 | `pg_isready` |
| `backend` | `./backend` (Python 3.11, FastAPI) | 8000 | `GET /health` |
| `frontend` | `./frontend` (Next.js production build) | 3000 | backend must be healthy first |

## First run

```bash
git clone https://github.com/Asadalk/OpsPilot.git && cd OpsPilot
cp backend/.env.example backend/.env       # set GROQ_API_KEY, or set LLM_PROVIDER=mock to run without a key
docker compose up --build
```

Open http://localhost:3000 and sign in as `operator`/`operator`. Approvals need a different user, such as `admin`/`admin`.

On startup the backend:
1. checks its settings (when `ENVIRONMENT` is not `development`, it refuses default credentials);
2. applies the migrations;
3. ingests `/knowledge`.

## Configuration (`backend/.env`)

| Variable | Default | Meaning |
|---|---|---|
| `LLM_PROVIDER` | `groq` | `groq`, `gemini`, or `mock` |
| `GROQ_API_KEY`, `GROQ_MODEL` | none, `openai/gpt-oss-120b` | Groq access |
| `GROQ_TOKENS_PER_MINUTE` | `8000` | client-side pacing (free tier is 8000; Developer tier is 250000) |
| `MOCK_LLM_MODE` | `normal` | `timeout`, `malformed`, or `unavailable` for failure demos |
| `CUSTOMER_CONFIG` | unset | path to a customer TOML file, such as `/app/config/customers/acme-payments.toml` |
| `LLM_TIMEOUT_SECONDS`, `TOOL_TIMEOUT_SECONDS`, `RETRIEVAL_TIMEOUT_SECONDS` | 25, 5, 5 | per-step timeouts |
| `JWT_SECRET`, `AUTH_USERS_JSON` | development values | replace both, and set `ENVIRONMENT` to anything other than `development`, outside local use |

## Data

- PostgreSQL data lives in the `postgres_data` volume and survives `docker compose down` and `up`.
- `docker compose down -v` deletes it. The next start re-seeds the simulator from the migrations.

## Checks without the UI

```bash
docker compose exec backend pytest -q tests                  # test suite (separate test database)
docker compose exec backend python -m app.demo.failures all  # failure-injection cases
```

## Public demo on Azure (what is deployed)

Decision: the cheapest setup that works is one small Linux VM running `docker compose` (PostgreSQL with pgvector, the
backend, the frontend) behind Caddy, which obtains a Let's Encrypt certificate for the VM's Azure DNS name. A managed
setup (Container Apps plus Flexible Server) would be several times the monthly cost for a demo with a handful of users.
The subscription only allows a few regions; the VM is a `Standard_B2als_v2` in East Asia with a 40 GB standard SSD.

Files: `deploy/azure/docker-compose.yml`, `Caddyfile`, `demo.env.example`. The real `demo.env` and `.env` are generated
on the VM and are never committed.

Safety settings used:

- `ENVIRONMENT=production`: the backend refuses to start with a development `JWT_SECRET` or a password equal to its username.
- New random `JWT_SECRET` and new account passwords; the default `admin/admin` style accounts do not exist (checked: 401).
- Only ports 80 and 443 are public; SSH is limited to the operator's IP; Postgres and the backend have no public port.
- `LLM_PROVIDER=mock`: no Groq key on the server. A live model can be enabled by setting `LLM_PROVIDER=groq` and
  `GROQ_API_KEY` in `demo.env`; then `DEMO_RUNS_PER_HOUR_PER_USER` and `DEMO_LIVE_RUNS_PER_DAY` cap spend, and with
  `DEMO_MOCK_FALLBACK=true` a run over the daily budget, or one where the model call fails, is retried on the offline agent
  and labelled (`X-OpsPilot-Mode: mock-fallback`, plus a banner in the UI).
- `LOGIN_ATTEMPTS_PER_10_MIN` throttles sign-in per client address.
- `DEMO_RESET_ENABLED=true` (demo only) turns on a **Reset demo data** button for admins (`POST /demo/reset`) and a reset
  every `DEMO_RESET_INTERVAL_MINUTES` (default 60, `0` = no schedule). A reset restores the seeded incidents, services,
  deployments, logs and metrics and deletes all runs, approvals, agent events and audit events, so the next visitor
  starts clean. Those two event tables are append-only by design; the reset switches their protection off only inside
  its own transaction, then back on, and writes a `demo.reset` audit event. The scheduled reset waits while an approval
  requested in the last 10 minutes is still pending, so it does not cut off a visitor mid-flow. Never enable this
  outside a disposable demo: it erases the audit history. With it off (the default) the endpoint answers 404.
- Limits are per process, so they hold for this single VM, not for several replicas.
- Everything the agent can write to is the simulator database; nothing connects to real infrastructure.

Update: copy the source to the VM and run `docker compose up -d --build` in `deploy/azure`. Stop the spend:
`az group delete -n opspilot-demo-rg` (or `az vm deallocate`). Rough cost: about $0.04 per hour for the VM plus disk and
public IP, so roughly $30 to $35 a month if left running.

### Why the public demo runs the offline agent

A live model was tried on the VM and does not work from Azure: Groq's API answers every request from the VM with
`403 Forbidden` from Cloudflare, with or without a key. A second, freshly allocated Azure public IP gave the same
response, so the block appears to cover Azure address ranges, not one address. The same key works from a home
connection. The deployment therefore runs `LLM_PROVIDER=mock` with no model key on the server. The fallback path was
tested against this failure: the run completed on the offline agent and was labelled `mock-fallback`.
Options to get a live model on a public host: run the backend where Groq is reachable (another cloud, or a home machine
behind a tunnel), or send model calls through a relay hosted elsewhere.
