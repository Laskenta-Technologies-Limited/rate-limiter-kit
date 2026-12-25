"""Protect a FastAPI app.

    pip install fastapi uvicorn
    uvicorn examples.fastapi_app:app --reload
"""

from fastapi import FastAPI

from ratelimit import RateLimitMiddleware

app = FastAPI(title="Rate limited API")
app.add_middleware(
    RateLimitMiddleware,
    rate="60/minute",                                       # default for every client IP
    rules={"/auth/login": "5/minute", "/otp": "3/10minutes"},  # stricter on sensitive routes
    exempt=["/health", "/docs", "/openapi.json"],
)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/auth/login")
def login():
    return {"token": "demo"}


@app.get("/products")
def products():
    return [{"id": 1, "name": "Laptop"}]
