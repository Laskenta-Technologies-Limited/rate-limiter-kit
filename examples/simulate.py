"""See how each algorithm reacts to the same bursty traffic.

    python examples/simulate.py
"""

import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ratelimit import ALGORITHMS  # noqa: E402


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def traffic(seed=1):
    rng = random.Random(seed)
    t = 0.0
    events = []
    while t < 120:
        burst = rng.random() < 0.1
        for _ in range(rng.randint(15, 30) if burst else 1):
            events.append(t)
        t += rng.expovariate(1.2)
    return events


events = traffic()
print(f"{len(events)} requests over 120 s, limit 30 per 30 s\n")
print(f"{'algorithm':<16}{'allowed':>9}{'blocked':>9}{'max in any 30 s':>18}")
for name, cls in ALGORITHMS.items():
    clock = Clock()
    lim = cls(30, 30, clock=clock)
    allowed = []
    for t in events:
        clock.t = t
        if lim.allow("client").allowed:
            allowed.append(t)
    worst = max(sum(1 for x in allowed if s <= x < s + 30) for s in allowed)
    print(f"{name:<16}{len(allowed):>9}{len(events) - len(allowed):>9}{worst:>18}")
