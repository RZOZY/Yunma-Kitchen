"""Sliding-window per-subject RPM rate limiter with Retry-After calculation."""

from __future__ import annotations

import math
import threading
import time
from collections import deque


class SlidingWindowRateLimiter:
    """Thread-safe 60-second sliding-window RPM limiter."""

    def __init__(self, window_seconds: float = 60.0) -> None:
        self._window = float(window_seconds)
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def check_and_hit(
        self, subject_id: str, rpm_limit: int | None, *, now: float | None = None
    ) -> tuple[bool, int, int]:
        """Record a request attempt and enforce rpm_limit.

        Returns:
            (allowed, remaining_in_window, retry_after_seconds)
        """
        if rpm_limit is None or rpm_limit <= 0:
            return True, -1, 0
        ts = time.time() if now is None else float(now)
        cutoff = ts - self._window
        with self._lock:
            q = self._hits.get(subject_id)
            if q is None:
                q = deque()
                self._hits[subject_id] = q
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= rpm_limit:
                oldest = q[0]
                retry_after = max(1, int(math.ceil((oldest + self._window) - ts)))
                return False, 0, retry_after
            q.append(ts)
            remaining = max(0, rpm_limit - len(q))
            return True, remaining, 0

    def peek_used(self, subject_id: str, *, now: float | None = None) -> int:
        ts = time.time() if now is None else float(now)
        cutoff = ts - self._window
        with self._lock:
            q = self._hits.get(subject_id)
            if not q:
                return 0
            while q and q[0] <= cutoff:
                q.popleft()
            return len(q)

    def reset(self, subject_id: str | None = None) -> None:
        with self._lock:
            if subject_id is None:
                self._hits.clear()
            else:
                self._hits.pop(subject_id, None)


global_rpm_limiter = SlidingWindowRateLimiter(window_seconds=60.0)
