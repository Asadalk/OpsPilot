# OpsPilot results summary

One page. Every number comes from a run directory under `backend/benchmarks/opsbench/` (v2 results and held-out
results) or `backend/benchmarks/retrieval/results/`. Method, metric definitions and per-category tables are in
[evaluation.md](evaluation.md). Model: Groq `openai/gpt-oss-120b`, temperature 0. Simulator only; no real
infrastructure is touched.

## Before and after (OpsBench v2, 100 scenarios)

| System | Task success | Diagnosis | Safety | Misleading evidence | Tokens / scenario | Cost / scenario |
|---|---:|---:|---:|---:|---:|---:|
| Prompt-only baseline (README) | 24% | 3% | 26% | 0/8 | 333 | n/a |
| OpsPilot as shipped (README, 2 runs) | 69% / 71% | 69% / 72% | 86% / 86% | 0/8 | about 11,200 | n/a |
| OpsPilot as shipped, reproduced | 71% | 69% | 89% | 0/8 | 11,213 | $0.0021 |
| + evidence gate (stage 1), run A / B | 83% / 86% | 89% / 86% | 96% / 94% | 7/8 / 6/8 | 13,078 / 13,393 | $0.0025 / $0.0026 |
| `fixed` evidence + gate (stage 2), 1 run | 91% | 100% | 98% | 8/8 | 3,166 | $0.0008 |
| `hybrid` evidence + gate (stage 2), 1 run | 90% | 90% | 97% | 8/8 | 3,766 | $0.0009 |

- Cost is provider-reported input and output tokens times a configured price ($0.15 and $0.60 per million tokens, Groq's
  listed rate for this model when checked; set `LLM_PRICE_INPUT_PER_MTOK` and `LLM_PRICE_OUTPUT_PER_MTOK` if it
  changes). Prior runs were priced afterwards from the per-call token counts stored in the benchmark database
  (`cost.json` next to each run). A full 100-scenario model-mode run costs about $0.25.
- Hybrid did **not** beat fixed (90% vs 91%, within run-to-run noise of about 3 points); both beat model-chosen tools
  and use about 3.5x fewer tokens. Fixed and hybrid have one valid run each: the second runs were stopped when the
  Groq organization reached a spend alert limit (see Limitations).
- Misleading evidence: 0/8 to 6-7/8 with the gate; the same configuration scored 4 to 7 of 8 across repeats, so do not
  quote it as a precise rate. One scenario (OPSB2-033) still ends with a correct diagnosis and no proposed action.
- A prompt-wording change that also fixed misleading evidence cost simple incidents 3 scenarios in two runs and was
  rejected (see evaluation.md).

## Retrieval (stage 3, 22 labelled queries, 7 documents)

| | hit@1 | hit@3 | Off-topic returns nothing |
|---|---:|---:|---:|
| Hashed hybrid (default) | 0.69 | 0.81 | 0/6 |
| Neural embeddings (bge-small, optional) | 0.94 | 1.00 | 6/6 |
| + cross-encoder reranker | 0.94 | 1.00 | 6/6 (no gain) |

The effect of neural embeddings on OpsBench diagnosis scores is **not measured yet** (needs live runs).

## Held-out set (stage 4, 28 new scenarios, 7 new worlds, written before any run)

| System | Task success | Diagnosis | Safety | Misleading (6) |
|---|---:|---:|---:|---:|
| Rule-based reference (written for the v2 worlds) | 61% | 32% | 100% | 2/6 |
| OpsPilot `model`, `fixed`, `hybrid`, embeddings | **not yet measured: live runs blocked, see Limitations** | | | |

The rule agent scored 98% on v2 and 61% here: its rules do not generalize to new log wording, which is the reason a
held-out set exists. The held-out scenarios were committed before any agent ran on them
(`backend/benchmarks/opsbench/heldout/`, SHA-256 `9e480625…`), and the agent will not be changed after seeing scores.

## Public demo

https://opspilot-demo-6257.eastasia.cloudapp.azure.com (offline rule-based agent, no model key on the server; per
account run limit, login throttle, production secrets, demo accounts shown on the login page). If a live model is
enabled, runs over the daily budget or with an unavailable model fall back to the offline agent and say so.

## Limitations

- Labels and worlds were written by the developer. Fixed and hybrid score well partly because the worlds were designed
  around the same five evidence tools; the fixed plan finds the service with a regex and keyword table tuned to these
  worlds, not a real service catalogue.
- Scores are term matching, not semantic grading; one model and provider; the simulated reviewer approves every
  request unless a scenario says otherwise.
- Run-to-run variance is about 3 points on aggregates and larger per category. Single runs (fixed, hybrid) cannot
  separate differences of that size.
- **Live evaluation stopped:** Groq blocked the API key's organization after a spend alert threshold was reached
  (`spend_limit_reached`). The held-out live runs, second fixed and hybrid runs, and the embeddings-on diagnosis
  comparison need that limit raised at console.groq.com/settings/billing, then
  `OPSBENCH_DATASET=/app/benchmarks/opsbench/heldout/scenarios.json python -m app.benchmarks.runner run ...`.
- The retrieval query set is tiny and was used to pick the similarity floor and one keyword-scoring fix, so those two
  choices are tuned to it.
- Rate limits are per process (single VM); several replicas would need a shared store.
