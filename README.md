# rate-limiter-kit

![tests](https://github.com/Laskenta-Technologies-Limited/rate-limiter-kit/actions/workflows/ci.yml/badge.svg)
![python](https://img.shields.io/badge/python-3.10%2B-blue)
![dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)

Five rate limiting algorithms, a function decorator and an ASGI middleware for FastAPI and Starlette, in one small dependency free package. Plus a simulator that shows how each algorithm behaves under real bursty traffic.

Useful in production, and one of the best ways to prepare for system design interviews.

Built by [Laskenta Technologies Limited](https://laskentatech.pro).

## Algorithms

| Algorithm | Memory | Bursts | Best for |
|---|---|---|---|
| `FixedWindow` | O(1) | can double at window edges | simple internal quotas |
| `SlidingWindowLog` | O(limit) | exact | low limits where precision matters (OTP, login) |
| `SlidingWindowCounter` | O(1) | near exact | public APIs at scale (default for the middleware) |
| `TokenBucket` | O(1) | allows controlled bursts | APIs where short bursts are fine |
| `LeakyBucket` | O(1) | smooths to a steady rate | protecting fragile downstream services |

All are thread safe, return rich decisions (`remaining`, `retry_after`, standard headers) and accept an injectable clock for testing.

## See the difference

```bash
python examples/simulate.py
```

```
365 requests over 120 s, limit 30 per 30 s

algorithm         allowed  blocked   max in any 30 s
fixed_window          120      245                52
sliding_log           120      245                30
sliding_window        116      249                32
token_bucket          149      216                47
leaky_bucket          149      216                47
```

Notice how the fixed window let 52 requests through in a single 30 second span even though the limit is 30. That is the edge burst problem, and it is why sliding windows exist.

## Protect a FastAPI app

```python
from fastapi import FastAPI
from ratelimit import RateLimitMiddleware

app = FastAPI()
app.add_middleware(
    RateLimitMiddleware,
    rate="60/minute",
    rules={"/auth/login": "5/minute", "/otp": "3/10minutes"},
    exempt=["/health"],
)
```

Blocked clients get `429 Too Many Requests` with `Retry-After` and `X-RateLimit-*` headers. Allowed responses carry the headers too, so well behaved clients can slow down on their own.

## Limit any function

```python
from ratelimit import rate_limited, RateLimitExceeded

@rate_limited("3/10minutes", key=lambda phone: phone)
def send_otp(phone):
    ...

try:
    send_otp("08031234567")
except RateLimitExceeded as exc:
    print(f"Try again in {exc.decision.retry_after:.0f} seconds")
```

Works on `async def` functions as well.

## Use the algorithms directly

```python
from ratelimit import TokenBucket

bucket = TokenBucket(limit=100, period=60)
decision = bucket.allow(key=user_id)
if not decision.allowed:
    return 429, decision.headers()
```

## Rate strings

`"100/minute"`, `"10/s"`, `"5000/hour"`, `"20/10s"`, `"3/10minutes"`, `"1000/day"`

## Scaling out

The included limiters keep state in process memory, which is right for a single server or worker. For several servers, keep the same algorithm but store state in Redis (an atomic Lua script per algorithm). Contributions of a Redis backend are welcome.

## Tests

```bash
pip install -r requirements.txt pytest
pytest -q
```

## License

MIT, Copyright 2026 Laskenta Technologies Limited. If this helped you in an interview or in production, please star it.
