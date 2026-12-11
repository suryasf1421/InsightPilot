"""Write rate limit: token bucket per client for mutating API requests (POST/PUT/PATCH/DELETE)."""
from __future__ import annotations

import math
import threading
import time

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class WriteRateLimiter:
    """`per_minute` requests refill continuously; up to `burst` may arrive at once. per_minute=0 disables the limit.

    In-process state: limits reset when the API restarts. The Streamlit UI calls the API from one address, so in
    practice this is a single shared budget for the whole UI.
    """

    def __init__(self, per_minute: int, burst: int, clock=time.monotonic) -> None:
        self.per_minute = per_minute
        self.rate = per_minute / 60.0
        self.burst = max(1, burst)
        self.enabled = per_minute > 0
        self._clock = clock
        self._buckets: dict[str, tuple[float, float]] = {}  # client -> (tokens, last refill time)
        self._lock = threading.Lock()

    def check(self, client: str) -> float | None:
        """Take one token for `client`. Returns None if allowed, else the seconds to wait before retrying."""
        if not self.enabled:
            return None
        now = self._clock()
        with self._lock:
            tokens, last = self._buckets.get(client, (float(self.burst), now))
            tokens = min(float(self.burst), tokens + (now - last) * self.rate)
            if tokens >= 1.0:
                self._buckets[client] = (tokens - 1.0, now)
                return None
            self._buckets[client] = (tokens, now)
            return (1.0 - tokens) / self.rate

    @staticmethod
    def retry_after_header(wait: float) -> str:
        return str(max(1, math.ceil(wait)))
