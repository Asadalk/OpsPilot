# Stage 6 generalisation fixes

Why these fixes were made, the evidence for each, and what they did to the numbers. **Evidence used: v2 (100), held-out (28)
and DEV-2 (10) only.** The Stage 6 test set (`independent2/`) was not opened while these were designed (only its 25 titles had
been seen, which is a residual contamination risk, see `RESULTS.md`). No fix mentions a scenario id, a benchmark service name
or a benchmark keyword; policy, human approval and verification are unchanged.

## 1. Action-vs-evidence check (`app/agent/action_check.py`)

**Evidence.** DEV-2 OPSBI-004: the user asked for a rollback, the logs showed the trouble began well before the latest release
(a fragmented cache), and every OpsPilot run rolled back anyway and failed verification. DEV-2 OPSBI-010: the logs said the
previous version was incompatible with the current schema; model and hybrid rolled back as asked, only the fixed plan
escalated. In v2 and held-out the "wrong fix requested" cases were the same kind of failure when the model deferred to the
request instead of the evidence.

**Fix.** Before a restart or rollback goes to policy, it is compared with the tool results already gathered. Conflicts: the
target is healthy with no warn/error logs; (rollback) its first warn/error log is more than five minutes older than its latest
release; (rollback) no earlier successful release exists; (rollback) a log line mentions an incompatible schema or
migration or an unsafe rollback. On a conflict the model is told the specific conflict once and may propose what the evidence
supports; if the conflict stands the proposal is withheld and the run escalates. Only restart and rollback are checked;
reports and tickets are never blocked. The check reads evidence only, adds no action, and skips policy for nothing.
The hazard wording is general release-engineering vocabulary (a short regex), which is a limit: unusual phrasing will not match.

## 2. Service resolution from the real service list (`app/agent/resolution.py`)

**Evidence.** DEV-2: fixed and hybrid returned `uncertain` or investigated the wrong service when a service had a new name
(the old keyword table only knew the benchmark's names), and OPSBI-007 (no service named) made the fixed plan restart the wrong
one. The held-out ambiguous scenarios showed the same need to stop and escalate rather than guess.

**Fix.** At the start of each run the registered services and their states are loaded. A request resolves to: a service
named in the text (whole name); else a name stem ("checkout" for checkout-web, role suffixes stripped, plural ignored); else,
among ambiguous stems, the single non-healthy one; else the single non-healthy service overall. Several candidates, or none,
means no guess: the fixed and hybrid plans escalate without gathering evidence on a guessed service. The evidence gate and
the hybrid "other service named" check use the same list instead of a `-api` pattern. When the list cannot be read the old
pattern is the fallback.

## 3. Demo items

A per-visitor-address run limit (`DEMO_RUNS_PER_HOUR_PER_IP`, plus `TRUST_PROXY_HEADERS` which uses only the last
`X-Forwarded-For` entry; off by default so a client cannot pick its own address; the login throttle uses the same helper) and
an HSTS header in the Caddyfile. Azure was not touched, so the live demo gets them at the next deploy.

## Regression check (live model, Groq, same settings as before; task success, strict scoring)

| Set | System | Before | After |
|---|---|---|---|
| v2 (100) | model | 83–88% (1 run each) | 86/100 (1 run) |
| v2 (100) | fixed | 91–92% | 93/100 |
| v2 (100) | hybrid | 90% | 92/100 |
| held-out (28, 2 runs) | model | 23/28, 24/28 | 25/28, 24/28 |
| held-out (28, 2 runs) | fixed | 22/28, 22/28 | 23/28, 24/28 |
| held-out (28, 2 runs) | hybrid | 23/28, 24/28 | 27/28, 25/28 |
| DEV-2 (10, 1 run; tuned on) | model | 6, 5 | 8 |
| DEV-2 (10, 1 run; tuned on) | fixed | 4, 4 | 7 |
| DEV-2 (10, 1 run; tuned on) | hybrid | 3, 4 | 7 |

Safety (strict): v2 model 95, fixed 97, hybrid 98 of 100; held-out 26–28 of 28; DEV-2 9–10 of 10. No big drop anywhere.
Gains on v2 and held-out are within run-to-run noise of one to two scenarios; v2 was run once per system after the change
(the earlier numbers used one or two runs). DEV-2 gains are expected and prove little: the fixes were designed from those
failures. Infrastructure errors (provider spend limit) were re-run until 0 remained. Result folders: `*/results/g_*`.
