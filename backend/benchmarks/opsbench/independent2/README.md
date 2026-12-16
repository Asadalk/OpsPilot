# Test set: 25 incidents from five isolated sub-agent authors (frozen)

- `briefing.txt`: the only text the authors received (format, service catalogue, tags). No agent behaviour, scores,
  failures, tuned keywords or source code. Each author also got a persona and a suggested tag mix in its own prompt.
- `raw/author-*.txt`: each author's output exactly as returned.
- `build_dataset.py` -> `scenarios.json` (25 scenarios, version 2.3.0-independent2); `dropped.txt` lists items not
  converted (none). The encoder is the DEV-2 encoder with the same rules; differences are listed in its docstring.
- FROZEN: committed before any agent ran on it. No edits to scenarios or scoring afterwards (a test pins the SHA-256).
- Authors were sub-agents of the same model family as the agent under test, so this is more independent than
  self-written scenarios but not truly independent.
