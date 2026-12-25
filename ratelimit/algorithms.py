"""Five classic rate limiting algorithms.

Every limiter exposes allow(key) -> Decision. They are thread safe and accept
an injectable clock so behaviour can be tested deterministically.
"""

from __future__ import annotations

import math
import re
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass


@dataclass(frozen=True)
class Decision:
    allowed: bool
    limit: int
    remaining: int
    retry_after: float  # seconds until the next request would be allowed (0 if allowed)
    reset_after: float  # seconds until the limiter is fully reset

    def headers(self) -> dict:
        h = {"X-RateLimit-Limit": str(self.limit), "X-RateLimit-Remaining": str(max(self.remaining, 0)),
             "X-RateLimit-Reset": str(math.ceil(self.reset_after))}
        if not self.allowed:
            h["Retry-After"] = str(max(1, math.ceil(self.retry_after)))
        return h


class _Base:
    def __init__(self, limit: int, period: float, clock=time.monotonic):
        if limit <= 0 or period <= 0:
            raise ValueError("limit and period must be positive")
        self.limit = limit
        self.period = float(period)
        self.clock = clock
        self._lock = threading.Lock()

    def allow(self, key: str = "global", cost: int = 1) -> Decision:
        with self._lock:
            return self._allow(key, cost, self.clock())

    def _allow(self, key, cost, now) -> Decision:
        raise NotImplementedError


class FixedWindow(_Base):
    """Count requests per calendar window. Simple, but allows bursts at window edges."""

    def __init__(self, limit, period, clock=time.monotonic):
        super().__init__(limit, period, clock)
        self._windows = {}

    def _allow(self, key, cost, now):
        window = int(now // self.period)
        start, count = self._windows.get(key, (window, 0))
        if start != window:
            start, count = window, 0
        reset = (window + 1) * self.period - now
        if count + cost > self.limit:
            return Decision(False, self.limit, self.limit - count, reset, reset)
        self._windows[key] = (start, count + cost)
        return Decision(True, self.limit, self.limit - count - cost, 0.0, reset)


class SlidingWindowLog(_Base):
    """Keeps a timestamp per request. Exact, but memory grows with the limit."""

    def __init__(self, limit, period, clock=time.monotonic):
        super().__init__(limit, period, clock)
        self._logs = defaultdict(deque)

    def _allow(self, key, cost, now):
        log = self._logs[key]
        while log and log[0] <= now - self.period:
            log.popleft()
        if len(log) + cost > self.limit:
            retry = log[len(log) + cost - self.limit - 1] + self.period - now if log else self.period
            return Decision(False, self.limit, self.limit - len(log), retry, log[-1] + self.period - now)
        log.extend([now] * cost)
        return Decision(True, self.limit, self.limit - len(log), 0.0, log[-1] + self.period - now)


class SlidingWindowCounter(_Base):
    """Weighted blend of the current and previous window. Near exact with O(1) memory.
    This is the approach used by many large API gateways."""

    def __init__(self, limit, period, clock=time.monotonic):
        super().__init__(limit, period, clock)
        self._state = {}

    def _allow(self, key, cost, now):
        window = int(now // self.period)
        cur_w, cur, prev = self._state.get(key, (window, 0, 0))
        if cur_w == window - 1:
            prev, cur = cur, 0
        elif cur_w != window:
            prev, cur = 0, 0
        elapsed = (now % self.period) / self.period
        estimated = prev * (1 - elapsed) + cur
        reset = (window + 1) * self.period - now
        if estimated + cost > self.limit:
            # time until the previous window's weight drops enough
            needed = estimated + cost - self.limit
            retry = min(reset, (needed / prev) * self.period) if prev else reset
            self._state[key] = (window, cur, prev)
            return Decision(False, self.limit, int(self.limit - estimated), retry, reset)
        self._state[key] = (window, cur + cost, prev)
        return Decision(True, self.limit, int(self.limit - estimated - cost), 0.0, reset)


class TokenBucket(_Base):
    """Tokens refill steadily; bursts up to `limit` are allowed. The usual choice for public APIs."""

    def __init__(self, limit, period, clock=time.monotonic):
        super().__init__(limit, period, clock)
        self.rate = limit / self.period
        self._buckets = {}

    def _allow(self, key, cost, now):
        tokens, last = self._buckets.get(key, (float(self.limit), now))
        tokens = min(self.limit, tokens + (now - last) * self.rate)
        if tokens >= cost:
            tokens -= cost
            self._buckets[key] = (tokens, now)
            return Decision(True, self.limit, int(tokens), 0.0, (self.limit - tokens) / self.rate)
        self._buckets[key] = (tokens, now)
        return Decision(False, self.limit, int(tokens), (cost - tokens) / self.rate, (self.limit - tokens) / self.rate)


class LeakyBucket(_Base):
    """Requests fill a bucket that drains at a constant rate; smooths traffic to a steady flow."""

    def __init__(self, limit, period, clock=time.monotonic):
        super().__init__(limit, period, clock)
        self.leak_rate = limit / self.period
        self._levels = {}

    def _allow(self, key, cost, now):
        level, last = self._levels.get(key, (0.0, now))
        level = max(0.0, level - (now - last) * self.leak_rate)
        if level + cost > self.limit:
            self._levels[key] = (level, now)
            return Decision(False, self.limit, int(self.limit - level),
                            (level + cost - self.limit) / self.leak_rate, level / self.leak_rate)
        level += cost
        self._levels[key] = (level, now)
        return Decision(True, self.limit, int(self.limit - level), 0.0, level / self.leak_rate)


ALGORITHMS = {
    "fixed_window": FixedWindow,
    "sliding_log": SlidingWindowLog,
    "sliding_window": SlidingWindowCounter,
    "token_bucket": TokenBucket,
    "leaky_bucket": LeakyBucket,
}


def parse_rate(rate: str) -> tuple[int, float]:
    """'100/minute', '10/s', '5000/hour', '20/10s', '3/minutes' -> (limit, period_seconds)"""
    units = {"s": 1, "sec": 1, "second": 1, "m": 60, "min": 60, "minute": 60, "h": 3600, "hour": 3600,
             "d": 86400, "day": 86400}
    count, _, per = rate.strip().lower().partition("/")
    match = re.fullmatch(r"(\d*)\s*([a-z]+)", per.strip())
    if not match or not count.strip().isdigit():
        raise ValueError(f"Invalid rate {rate!r}, expected something like '100/minute'")
    digits, unit = match.groups()
    if unit not in units and unit.endswith("s") and unit[:-1] in units:
        unit = unit[:-1]
    if unit not in units:
        raise ValueError(f"Unknown rate unit in {rate!r}")
    return int(count), float(digits or 1) * units[unit]
