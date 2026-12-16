"""Small in-memory limits that keep a public demo from draining the model key or being brute-forced.

State lives in this process only: fine for the single-container demo, not for several replicas (use a shared
store such as Redis there). Limits are off (0) in development.
"""

from __future__ import annotations

import time
from collections import defaultdict, deque
from threading import Lock


def client_ip(request) -> str:
    """The visitor's address. X-Forwarded-For is used (last entry only) when TRUST_PROXY_HEADERS is on; otherwise it is
    ignored, so a client cannot choose its own address by sending the header."""
    from app.core.config import settings

    if settings.trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for", "")
        last = forwarded.split(",")[-1].strip()
        if last:
            return last
    return request.client.host if request.client else "unknown"


class SlidingWindowLimiter:
    """Allow at most `limit` events per `window_seconds` for each key; limit <= 0 disables it."""

    def __init__(self, limit: int, window_seconds: float):
        self.limit = limit
        self.window = window_seconds
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def _prune(self, events: deque[float], now: float) -> None:
        while events and now - events[0] >= self.window:
            events.popleft()

    def allow(self, key: str) -> bool:
        """Record one event and return True, or return False (recording nothing) when over the limit."""
        if self.limit <= 0:
            return True
        now = time.monotonic()
        with self._lock:
            events = self._events[key]
            self._prune(events, now)
            if len(events) >= self.limit:
                return False
            events.append(now)
            return True

    def retry_after(self, key: str) -> int:
        with self._lock:
            events = self._events[key]
            self._prune(events, time.monotonic())
            return max(1, int(self.window - (time.monotonic() - events[0]))) if events else 1
