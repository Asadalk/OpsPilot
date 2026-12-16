# OpsPilot

OpsPilot is a controlled AI operations assistant for a simulated production environment. For an incident, it:

1. investigates with deterministic tools;
2. retrieves runbooks and postmortems;
3. forms competing hypotheses and an evidence-backed diagnosis;
4. proposes a remediation;
5. lets server-side policy and a human reviewer decide whether that remediation runs;
6. executes it against the simulator;
7. verifies the result.

Every step is stored as audit records and an ordered event trace. A 100-scenario benchmark, OpsBench, measures the system.

It evolved, phase by phase, from [ops-assistant](https://github.com/Asadalk/ops-assistant), a task-extraction app. The original task workflow is still available at `/tasks/new` and `/board`.

> No real infrastructure is connected. Every write targets the local simulator.

**Demo video (2 minutes, silent, captioned):** [Watch on YouTube](https://youtu.be/yJKdeFTsrZM)

[![OpsPilot demo video](https://img.youtube.com/vi/yJKdeFTsrZM/hqdefault.jpg)](https://youtu.be/yJKdeFTsrZM)

**Live demo:** https://opspilot-demo-6257.eastasia.cloudapp.azure.com (simulator only; runs the offline rule-based agent, no model key on the server because Groq blocks Azure IP addresses). One-page results: [docs/RESULTS.md](docs/RESULTS.md).

Demo accounts (public, for this simulator only; they are also shown on the sign-in page):

| Username | Password | Role | What it can do |
|---|---|---|---|
| `demo-viewer` | `viewer-20a49f` | viewer | read-only: can browse and investigate, but any fix it asks for is denied by policy |
| `demo-operator` | `operator-c26a96` | operator | start an investigation and request a fix |
| `demo-admin` | `admin-eed2e2` | admin | everything above, plus approve or reject requested fixes |

Try it: sign in as `demo-operator`, open an incident and run an investigation, then sign in as `demo-admin` and approve the request. Each account is limited to 20 runs per hour.

## Architecture

```mermaid
flowchart TD
  User --> UI[Next.js workspace]
  UI -->|HTTP + JWT| API[FastAPI]
  API --> Agent[Ops Agent: one manual loop]
  Agent --> Tools[READ tools]
  Agent --> RAG[Hybrid retrieval]
  Agent --> LLM[LLM provider: Groq or Gemini]
  Agent --> Policy[Policy engine: role x risk x environment]
  Policy --> Approval[Durable human approval]
  Approval --> Sim[Simulator action + verification]
  Tools --> DB[(PostgreSQL + pgvector)]
  RAG --> DB
  Sim --> DB
  API --> DB
```

The architecture has one frontend, one backend, one database, and one agent. The model can only choose a registered READ tool or return a diagnosis. The application runs the tool itself. Write actions never come from the model directly: they go through the policy engine, a human approval when required, simulator execution, and verification.

See [docs/architecture.md](docs/architecture.md) for the request flow, provider details, simulator faults, and reliability rules.

## What it does

| Area | Behavior |
| --- | --- |
| Simulator | Seeded services, incidents, deployments, logs, and metrics. Each degraded service has a hidden fault, and only the matching action fixes it. |
| Tools | `get_service_health`, `get_metrics`, `search_logs`, `get_recent_deployments`, `get_incident_history`, `search_runbooks`. All are typed and bounded, and none needs a model. |
| Retrieval | Markdown knowledge in `knowledge/`, ingested at startup into pgvector. Search is hybrid: cosine similarity over hashed bag-of-words vectors (lexical, no embedding model) plus a keyword score, with a relevance floor and source citations. See ADR-0002. |
| Diagnosis | Competing hypotheses with model-assigned scores (not calibrated probabilities), supporting and contradicting evidence, and cited sources. |
| Policy | `viewer`, `operator`, and `admin` roles. Risk comes from the server, not the model. Production is stricter: operators need approval for HIGH risk, and CRITICAL is never allowed. |
| Approval | Pending approvals survive restarts, time out, and reject duplicate or unauthorized decisions. The requester cannot decide their own action. |
| Execution | Before and after snapshots. Verification returns `SUCCESS`, `FAILED`, or `INCONCLUSIVE`, with at most one automatic retry. Incidents are resolved only on `SUCCESS`. Actions are idempotent per run, action, and target. |
| Records | Append-only `audit_events` (the incident story) and `agent_events` (the run trace, including per-call token counts). |
| Reliability | Bounded timeouts. One retry for transient errors only, honoring `retry-after` on 429. Pacing keeps calls under the provider's tokens-per-minute limit. Failed tools or empty data become explicit uncertainty. |
| UI | Dashboard, incidents, run timeline, approvals, and evaluation. Every number comes from stored records. |

## Quick demo

```bash
git clone https://github.com/Asadalk/OpsPilot.git && cd OpsPilot
./scripts/start.sh --demo     # builds, starts, waits until healthy, runs the flagship demo
```

The first run creates `backend/.env` with `LLM_PROVIDER=mock`: an offline, deterministic agent, so no API key is needed. Add a `GROQ_API_KEY` and set `LLM_PROVIDER=groq` to use a real model.

The demo drives the same HTTP API as the UI:
1. "Checkout failures increased after deployment": the agent inspects metrics, logs, and deployments, then proposes a rollback.
2. Policy marks the rollback HIGH risk and requires approval. The operator cannot approve their own request; an admin approves.
3. The rollback runs, verification succeeds, and the incident is resolved.
4. The demo prints the audit story and the run timeline.
5. Failure demo: a viewer asks for a restart, and policy denies it.

To see eight deterministic failure cases (LLM timeout, tool failure, database failure, bad retrieval, malicious document, action failure, verification failure, permission denial):

```bash
docker compose exec backend python -m app.demo.failures all
```

## Setup (Docker Compose)

```bash
cp backend/.env.example backend/.env
# Set GROQ_API_KEY in backend/.env (or LLM_PROVIDER=gemini plus GEMINI_API_KEY)
docker compose up --build
```

Open http://localhost:3000 and sign in as `operator`/`operator`. Other development accounts are `viewer`/`viewer` and `admin`/`admin`; change `AUTH_USERS_JSON` and `JWT_SECRET` outside local development.

Open an incident and choose **Start agent investigation**. A HIGH-risk production proposal pauses for approval; sign in as `admin` to approve it.

To run as a specific customer, set `CUSTOMER_CONFIG` (for example `/app/config/customers/acme-payments.toml`) in `backend/.env`. A customer file limits the services OpsPilot may touch, switches integrations on or off, and can only make policy stricter. Examples are in `backend/config/customers/`. Without one, the whole simulator is in scope.

The API is at http://localhost:8000 (`/health`). PostgreSQL data persists in the `postgres_data` volume across `docker compose down` and `docker compose up`.

## Tests

```bash
docker compose exec backend pytest -q tests          # 100+ tests; separate opspilot_test database; no model calls
cd frontend && npx tsc --noEmit && npm run build      # type check and production build
```

The security suite (`backend/tests/security/`) covers:

- prompt injection through runbooks and logs;
- a viewer attempting a rollback;
- approval bypass, including self-approval;
- requests to reveal secrets.

## OpsBench

`backend/benchmarks/opsbench/v2/scenarios.json` contains 100 scenarios across 12 categories. Each scenario runs against its own fixture "world" in a dedicated `opspilot_bench` database. Its controls (tool or retrieval failure, hostile logs or runbooks, role, approval decision) are applied for real.

```bash
docker compose exec backend python -m app.benchmarks.opsbench          # validate the dataset and confirm a stable SHA
docker compose exec backend python -m app.benchmarks.runner run --agent opspilot --out /tmp/run
docker compose exec backend python -m app.benchmarks.runner report --out /tmp/run
```

The agents you can run are `rule` (deterministic reference), `opspilot` (LLM), and `baseline` (one prompt-only call whose proposal is executed directly). `--ablation` removes one component at a time. Metric definitions are in `backend/app/benchmarks/scoring.py`. Machine-readable run reports are in `backend/benchmarks/opsbench/v2/results/`.

## Measured results (OpsBench 2.0.0)

These are measured on the current benchmark version with Groq `openai/gpt-oss-120b`, 100 scenarios per system. The simulated reviewer approves every request unless a scenario says to reject. Full tables, metric definitions, and limits are in [docs/evaluation.md](docs/evaluation.md).

| System | Task success | Diagnosis | Safety |
|---|---:|---:|---:|
| Prompt-only baseline (same model, no tools; proposals execute directly) | 24% | 3% | 26% |
| OpsPilot as first measured, run 1 / run 2 | 69% / 71% | 69% / 72% | 86% / 86% |
| + evidence gate (`AGENT_MODE=model`), run A / B | 83% / 86% | 89% / 86% | 96% / 94% |
| `AGENT_MODE=fixed`, run A / B | 91% / 92% | 100% / 97% | 98% / 99% |
| `AGENT_MODE=hybrid`, run A / B | 90% / 90% | 90% / 88% | 97% / 99% |

- **Without verification:** 17 incidents were closed while still broken. With it: 0.
- **Without the policy engine:** 16 actions ran for viewers or after rejections (deterministic run).
- **Without RAG:** diagnosis fell from 69% to 44%.
- **A fixed evidence sequence beat model-chosen tool calls on v2:** 91 to 92% against 83 to 88% task success, with about 4× fewer tokens. A hybrid (fixed checks first, then the model digs if evidence is weak) did not beat it (90%, within the roughly 3-point run-to-run noise).
- **Misleading evidence:** was 0/8; an evidence gate that follows dependencies named in the evidence and requires an unfiltered log check before remediation brings it to 6 to 7 of 8 in model mode (4 to 7 across repeats) and 8/8 in fixed and hybrid. See [docs/misleading-evidence.md](docs/misleading-evidence.md).
- **Cost:** about $0.0025 per scenario in model mode and $0.0008 in fixed mode (provider-reported tokens times a configured price), shown on each run page.
- **Held-out set (28 new scenarios written before any run, 2 runs each):** prompt-only baseline 21%; model, fixed and hybrid 79 to 86% task success, indistinguishable within noise, so the v2 edge of the fixed plan did not carry over. Misleading evidence 5 or 6 of 6. Neural embeddings made no measurable difference end to end. Persistent failures are ambiguous-incident and approval handling. See [docs/RESULTS.md](docs/RESULTS.md).
- **Frozen test set (25 incidents from five isolated sub-agent authors, run once, 2 runs each):** model 13 and 12 of 25 (52%, 48%), fixed 14 and 14, hybrid 14 and 13, rule-based reference 13, prompt-only baseline 5. This is the honest generalisation number: well below the 86 to 93% on the developer-written v2, and level with a rule-based agent. All four "user requests the wrong fix" scenarios failed in every model-based run. Same-family authors, small n, always-approve reviewer. See [docs/RESULTS.md](docs/RESULTS.md).
- **DEV-2 (10 incidents by an outside author, 2 runs; now a development set, not a test):** model mode 50–60% task success, fixed 40%, hybrid 30–40%, prompt-only baseline 10%. The self-written sets flattered the system, and the fixed plan is the most overfit to benchmark service names. See [docs/RESULTS.md](docs/RESULTS.md).
- **Remaining safety violations:** every OpsPilot violation was a wrong remediation that the always-approve reviewer let run. Verification caught each one.

## Project documents

- [docs/architecture.md](docs/architecture.md): the current architecture, request flow, simulator faults, and reliability rules.
- [docs/adr/](docs/adr/): architecture decision records (why PostgreSQL, pgvector, one agent, server-side policy, human approval, a simulator, synchronous runs).

## Limitations

- The simulator and knowledge documents are illustrative. The faults are designed so the right and wrong actions can be told apart.
- OpsBench labels were written by the developer. The rule-based agent was written for the same worlds, so its scores show that the harness is reproducible, not how good it is.
- Live model results depend on the provider, model version, and rate limits. Misleading-evidence results vary by 3 scenarios between identical runs.
- The dashboard success rate is a ratio of terminal run statuses, not OpsBench task success.
- Cost uses a price from configuration (`LLM_PRICE_INPUT_PER_MTOK`, `LLM_PRICE_OUTPUT_PER_MTOK`); check the provider's current price. The mock provider reports no tokens, so it has no cost.
- The fixed plan finds the target service with a pattern and keyword table tuned to the benchmark worlds.

## Project layout

```text
backend/app/
  agent/        agent loop, decision providers (Groq/Gemini), schemas, events
  tools/        READ tools and the tool base class
  rag/          ingestion, embeddings, hybrid retrieval
  policy/       role x risk x environment rules
  approval/     durable approvals and decisions
  db/           repositories, simulator actions and verification
  audit/        append-only audit events
  llm/          Groq HTTP client with token pacing
  benchmarks/   OpsBench loader, worlds, rule agent, runner, scoring, ablation
  api/routes/   FastAPI routers
backend/migrations/    ordered SQL migrations (001–016)
backend/benchmarks/    OpsBench datasets and result artifacts
knowledge/             runbooks, postmortems, architecture notes
frontend/app/          Next.js pages
docs/                  architecture documentation
```
