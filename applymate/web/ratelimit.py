"""Tiny in-memory sliding-window rate limiter for login and sign-up (one server process).
Slows down password guessing and sign-up spam; resets when the process restarts."""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, window: float) -> bool:
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] > window:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            if len(self._hits) > 50_000:          # keep memory bounded
                for k in [k for k, v in self._hits.items() if not v or now - v[-1] > 3600][:10_000]:
                    del self._hits[k]
            return True
