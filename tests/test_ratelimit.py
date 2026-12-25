import asyncio
import threading

import pytest

from ratelimit import (ALGORITHMS, FixedWindow, LeakyBucket, RateLimitExceeded, RateLimitMiddleware,
                       SlidingWindowCounter, SlidingWindowLog, TokenBucket, rate_limited)


class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


@pytest.mark.parametrize("cls", list(ALGORITHMS.values()))
def test_every_algorithm_enforces_limit_and_recovers(cls):
    clock = FakeClock()
    lim = cls(5, 10, clock=clock)
    results = [lim.allow("u").allowed for _ in range(8)]
    assert results[:5] == [True] * 5 and not any(results[5:])
    denied = lim.allow("u")
    assert denied.retry_after > 0 and "Retry-After" in denied.headers()
    clock.advance(25)
    assert lim.allow("u").allowed


@pytest.mark.parametrize("cls", list(ALGORITHMS.values()))
def test_keys_are_independent(cls):
    lim = cls(2, 60, clock=FakeClock())
    assert lim.allow("a").allowed and lim.allow("a").allowed and not lim.allow("a").allowed
    assert lim.allow("b").allowed


def test_token_bucket_refills_gradually():
    clock = FakeClock()
    tb = TokenBucket(10, 10, clock=clock)  # 1 token per second
    for _ in range(10):
        tb.allow("k")
    assert not tb.allow("k").allowed
    clock.advance(1.0)
    assert tb.allow("k").allowed
    assert not tb.allow("k").allowed
    d = tb.allow("k")
    assert d.retry_after == pytest.approx(1.0)


def test_fixed_window_edge_burst_vs_sliding_window():
    clock = FakeClock(59.0)
    fixed, sliding = FixedWindow(10, 60, clock=clock), SlidingWindowCounter(10, 60, clock=clock)
    for _ in range(10):
        fixed.allow("k")
        sliding.allow("k")
    clock.advance(2)  # new fixed window starts at t=60
    fixed_extra = sum(fixed.allow("k").allowed for _ in range(10))
    sliding_extra = sum(sliding.allow("k").allowed for _ in range(10))
    assert fixed_extra == 10      # fixed window lets a double burst through
    assert sliding_extra <= 1     # sliding window does not


def test_sliding_log_exact():
    clock = FakeClock()
    log = SlidingWindowLog(3, 10, clock=clock)
    for dt in (0, 3, 3):
        clock.advance(dt)
        assert log.allow("k").allowed
    assert not log.allow("k").allowed
    clock.advance(4.01)  # first request (t=1000) has now expired
    assert log.allow("k").allowed


def test_leaky_bucket_drains():
    clock = FakeClock()
    lb = LeakyBucket(4, 4, clock=clock)  # leaks 1 per second
    assert all(lb.allow("k").allowed for _ in range(4))
    assert not lb.allow("k").allowed
    clock.advance(2)
    assert lb.allow("k").allowed and lb.allow("k").allowed and not lb.allow("k").allowed


def test_thread_safety():
    lim = TokenBucket(100, 3600)
    allowed = []

    def worker():
        for _ in range(50):
            allowed.append(lim.allow("shared").allowed)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(allowed) == 100


def test_decorator_sync_and_async():
    @rate_limited("2/minute", key=lambda phone: phone)
    def send_otp(phone):
        return "sent"

    assert send_otp("0803") == "sent" and send_otp("0803") == "sent"
    with pytest.raises(RateLimitExceeded):
        send_otp("0803")
    assert send_otp("0805") == "sent"

    @rate_limited("1/minute")
    async def job():
        return 1

    assert asyncio.run(job()) == 1
    with pytest.raises(RateLimitExceeded):
        asyncio.run(job())


async def _call(app, path, ip="1.2.3.4"):
    messages = []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(msg):
        messages.append(msg)

    await app({"type": "http", "path": path, "headers": [(b"x-forwarded-for", ip.encode())], "client": ("9.9.9.9", 1)},
              receive, send)
    start = messages[0]
    return start["status"], dict((k.decode(), v.decode()) for k, v in start["headers"])


async def hello_app(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": b"hello"})


def test_asgi_middleware():
    app = RateLimitMiddleware(hello_app, rate="3/minute", rules={"/login": "1/minute"}, exempt=["/health"])

    async def scenario():
        codes = [(await _call(app, "/api"))[0] for _ in range(4)]
        assert codes == [200, 200, 200, 429]
        status, headers = await _call(app, "/api")
        assert headers["retry-after"] and headers["x-ratelimit-limit"] == "3"
        assert (await _call(app, "/api", ip="5.6.7.8"))[0] == 200
        assert [(await _call(app, "/login"))[0] for _ in range(2)] == [200, 429]
        assert [(await _call(app, "/health"))[0] for _ in range(10)] == [200] * 10

    asyncio.run(scenario())


def test_fastapi_integration():
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    api = fastapi.FastAPI()
    api.add_middleware(RateLimitMiddleware, rate="2/minute")

    @api.get("/ping")
    def ping():
        return {"pong": True}

    client = TestClient(api)
    assert [client.get("/ping").status_code for _ in range(3)] == [200, 200, 429]
