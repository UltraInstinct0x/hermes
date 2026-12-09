"""Sliding-window rate limiter for owner inbound (spec S09 R4). Stdlib only."""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable, Deque, Dict


class SlidingWindowLimiter:
    """At most ``max_events`` allowed per rolling ``window_s`` seconds, per key.

    The clock is injectable so tests are instant. Only allowed events consume budget;
    a rejected attempt is not recorded, so a flood cannot extend its own lockout.
    """

    def __init__(self, max_events: int, window_s: float,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.max_events = int(max_events)
        self.window_s = float(window_s)
        self._clock = clock
        self._events: Dict[str, Deque[float]] = {}
        self._lock = threading.Lock()

    def _live_events(self, key: str, now: float) -> Deque[float]:
        events = self._events.get(key)
        if events is None:
            return deque()
        while events and now - events[0] >= self.window_s:
            events.popleft()
        if not events:
            del self._events[key]
            return deque()
        return events

    def allow(self, key: str) -> bool:
        with self._lock:
            now = self._clock()
            events = self._live_events(key, now)
            if len(events) >= self.max_events:
                return False
            events.append(now)
            self._events[key] = events
            return True

    def count(self, key: str) -> int:
        with self._lock:
            return len(self._live_events(key, self._clock()))
