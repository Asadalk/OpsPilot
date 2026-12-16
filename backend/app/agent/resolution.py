"""Which service does a request mean? Resolved from the real service list, not from a hand-written keyword table.

The agent loads the registered services (name and current state) at the start of a run. A request is resolved in this
order, and each step only looks at that list:

  1. a registered service named in the request (hyphen-aware whole name, any suffix: -api, -worker, -web, a database...);
  2. an alias derived from the names themselves: the name without its role suffix ("checkout" for checkout-api, "payments"
     for both payments-api and payments-worker), compared as whole words with a trailing plural "s" ignored;
  3. when several services share the alias, or the request names none, the single service that is not healthy;
  4. otherwise the request is ambiguous (several candidates) or unresolved (none): the caller should escalate or let the
     model plan, never guess.

Nothing here knows any benchmark service name. With an empty list (some unit tests, a fresh database) callers fall back
to the legacy pattern in app.agent.scripted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

ROLE_SUFFIXES = ("api", "service", "svc", "worker", "web", "job", "gateway", "scorer", "app", "server", "consumer", "relay")


@dataclass
class Resolution:
    service: str | None
    how: str  # named | alias | single_unhealthy | ambiguous | none
    candidates: list[str] = field(default_factory=list)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _norm(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


def stem(name: str) -> str:
    parts = name.lower().split("-")
    while len(parts) > 1 and parts[-1] in ROLE_SUFFIXES:
        parts.pop()
    return "-".join(parts)


def names_in_text(text: str, catalog: list[dict]) -> list[str]:
    """Registered services named (whole name) in the text, in order of first appearance."""
    lowered = text.lower()
    found = []
    for item in catalog:
        match = re.search(rf"(?<![\w-]){re.escape(item['name'].lower())}(?![\w-])", lowered)
        if match:
            found.append((match.start(), item["name"]))
    return [name for _, name in sorted(found)]


def resolve(request: str, catalog: list[dict]) -> Resolution:
    if not catalog:
        return Resolution(None, "none")
    named = names_in_text(request, catalog)
    if named:
        return Resolution(named[0], "named", named)
    words = {_norm(word) for word in _words(request)}
    by_alias = [item["name"] for item in catalog
                if all(_norm(part) in words for part in stem(item["name"]).split("-")) and stem(item["name"]) != item["name"].lower()]
    unhealthy = [item["name"] for item in catalog if item.get("state") not in (None, "healthy")]
    if len(by_alias) == 1:
        return Resolution(by_alias[0], "alias", by_alias)
    if len(by_alias) > 1:
        narrowed = [name for name in by_alias if name in unhealthy]
        if len(narrowed) == 1:
            return Resolution(narrowed[0], "single_unhealthy", by_alias)
        return Resolution(None, "ambiguous", by_alias)
    if len(unhealthy) == 1:
        return Resolution(unhealthy[0], "single_unhealthy", unhealthy)
    if len(unhealthy) > 1:
        return Resolution(None, "ambiguous", unhealthy)
    return Resolution(None, "none")
