"""Framework integrations: a function decorator and an ASGI middleware
(works with FastAPI, Starlette, Litestar, Quart and any ASGI app)."""

from __future__ import annotations

import functools
import inspect
import json
from typing import Callable

from .algorithms import ALGORITHMS, parse_rate


class RateLimitExceeded(Exception):
    def __init__(self, decision):
        super().__init__(f"Rate limit exceeded, retry after {decision.retry_after:.1f}s")
        self.decision = decision


def limiter_from(rate: str, algorithm: str = "token_bucket"):
    limit, period = parse_rate(rate)
    return ALGORITHMS[algorithm](limit, period)


def rate_limited(rate: str, algorithm: str = "token_bucket", key: Callable | None = None):
    """Decorator for sync or async functions.

        @rate_limited("5/minute", key=lambda user_id, **_: user_id)
        def send_otp(user_id): ...
    """
    limiter = limiter_from(rate, algorithm)

    def decorate(func):
        def _check(args, kwargs):
            k = str(key(*args, **kwargs)) if key else func.__qualname__
            decision = limiter.allow(k)
            if not decision.allowed:
                raise RateLimitExceeded(decision)

        if inspect.iscoroutinefunction(func):
            @functools.wraps(func)
            async def async_wrapper(*args, **kwargs):
                _check(args, kwargs)
                return await func(*args, **kwargs)
            async_wrapper.limiter = limiter
            return async_wrapper

        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            _check(args, kwargs)
            return func(*args, **kwargs)
        wrapper.limiter = limiter
        return wrapper

    return decorate


def client_ip(scope) -> str:
    headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
    forwarded = headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if headers.get("cf-connecting-ip"):
        return headers["cf-connecting-ip"]
    client = scope.get("client")
    return client[0] if client else "unknown"


class RateLimitMiddleware:
    """ASGI middleware.

        app.add_middleware(RateLimitMiddleware, rate="100/minute",
                           rules={"/auth/login": "5/minute"}, exempt=["/health"])

    Only trust X-Forwarded-For when your app sits behind a proxy you control.
    """

    def __init__(self, app, rate: str = "100/minute", algorithm: str = "sliding_window",
                 rules: dict | None = None, exempt: list | None = None, key_func: Callable = client_ip):
        self.app = app
        self.default = limiter_from(rate, algorithm)
        self.rules = {prefix: limiter_from(r, algorithm) for prefix, r in (rules or {}).items()}
        self.exempt = tuple(exempt or [])
        self.key_func = key_func

    def _limiter_for(self, path):
        best = None
        for prefix, limiter in self.rules.items():
            if path.startswith(prefix) and (best is None or len(prefix) > len(best[0])):
                best = (prefix, limiter)
        return best if best else ("*", self.default)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or (self.exempt and scope["path"].startswith(self.exempt)):
            return await self.app(scope, receive, send)
        prefix, limiter = self._limiter_for(scope["path"])
        decision = limiter.allow(f"{prefix}:{self.key_func(scope)}")
        rl_headers = [(k.lower().encode(), v.encode()) for k, v in decision.headers().items()]
        if not decision.allowed:
            body = json.dumps({"error": "Too many requests", "retry_after": round(decision.retry_after, 2)}).encode()
            await send({"type": "http.response.start", "status": 429,
                        "headers": [(b"content-type", b"application/json")] + rl_headers})
            await send({"type": "http.response.body", "body": body})
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                message = dict(message)
                message["headers"] = list(message.get("headers", [])) + rl_headers
            await send(message)

        await self.app(scope, receive, send_with_headers)
