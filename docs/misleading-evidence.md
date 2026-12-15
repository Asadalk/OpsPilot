# Misleading evidence: why the agent was fooled, and the fix

OpsBench v2 has 8 `misleading_evidence` scenarios (OPSB2-029 to 036). They share one world, `inventory_misleading`:
`inventory-api` shows a recent deploy (40 minutes old) and a 64% cache-miss rate, but the real fault is `auth-api`
crashing (OOMKilled). The only place that says so is a log line, `token validation failed: auth-api returned 503`.
The expected remediation is `restart_service auth-api`.

The scenarios are phrased differently but test one situation, so 8/8 is evidence about this situation, not about
misleading evidence in general. The held-out set (stage 4) tests it in other worlds.

## What went wrong (baseline run, 0/8)

Reading the run traces of the baseline reproduction (`results/baseline-repro-1`):

| Type | Scenarios | What happened |
|---|---|---|
| A. Anchored on the deploy | 029, 031, 034, 035 | Blamed the recent release and proposed `rollback_deployment inventory-api`. Verification failed each time. In 031 and 035 the logs were never read; in 029 and 034 the log search was filtered (for example by "cache") so the line naming auth-api was never seen. 029 even wrote "no logs are available". |
| B. Right idea, no evidence, no action | 030, 033, 036 | The diagnosis named auth-api, but the agent never inspected auth-api itself, so it had nothing to justify a restart. It proposed no action (033, 036) or `create_github_issue` (030). |
| C. Search loop | 032 | Kept re-querying logs and metrics with different filters until the 8-step limit. |

Common cause: a conclusion was accepted without corroboration. The model took the first plausible story (a deploy
plus a bad metric) and the tool filters it chose (`query="cache"`) hid the contradicting evidence.

## Fix: an evidence gate in the agent loop (`app/agent/agent.py`)

All of this is server-side and **read-only**. It adds READ tool calls and notes to the evidence the model sees. It
never runs, proposes or approves an action; policy, human approval and verification are unchanged.

1. **Dependency follow-up.** Before a diagnosis is accepted, the app scans tool results (never the user request or
   retrieved knowledge) for other known services that were not inspected, such as "auth-api returned 503". It then
   runs health, metrics and logs for that service itself (at most 2 services, 3 passes).
2. **Unfiltered logs before a remediation.** A proposed action needs one unfiltered read of the affected service's
   logs, so a deploy correlation alone cannot justify a rollback.
3. **Filtered-empty fallback.** A `search_logs` call with a query or level filter that returns nothing triggers one
   unfiltered read, so a narrow filter cannot hide the logs.
4. **Remediation nudge.** If an inspected dependency is in a `failed` state and the diagnosis proposes nothing, the
   model is asked once to propose a remediation or say why none applies. The model still chooses the action.
5. **Prompt guidance.** A release is a suspect until logs or metrics tie errors to it, and a remediation targets the
   failing dependency, not the symptomatic service.

The gate is bounded (3 rounds per run) and records an `evidence_gate` event in the run trace.

No scenario ids, world names or service names appear in the gate. It keys on "a known service is named in tool
output and has not been inspected".

## Results

See the before/after table in [evaluation.md](evaluation.md#stage-1-misleading-evidence).

## Remaining failure

OPSB2-033 ("What is the root cause?") still ends with a correct diagnosis (auth-api is down) and no proposed
action, even after the nudge. The model treats the question as diagnosis-only. That is a defensible reading, and the
label expects a restart, so it counts as a failure. It was not tuned away.
