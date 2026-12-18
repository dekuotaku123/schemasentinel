"""Password-checking gateway in front of the local Ollama, for a hosted SchemaSentinel that uses your laptop's model.

Ollama has no authentication, so it must never be published directly.  This gateway listens on 127.0.0.1 only; Tailscale Funnel
publishes *the gateway* over HTTPS.  Every request must carry `Authorization: Bearer <SS_LLM_GATEWAY_TOKEN>`, and only the few
Ollama endpoints SchemaSentinel uses are forwarded (no model pulls, deletes or pushes).

Run it with scripts/llm_online.ps1 (which also starts the Funnel), or directly:
    backend\\.venv\\Scripts\\python.exe scripts\\llm_gateway.py
Configuration (environment or the repository's .env): SS_LLM_GATEWAY_TOKEN (required, >= 24 chars), SS_LLM_GATEWAY_PORT (default 11500),
OLLAMA_LOCAL_URL (default http://127.0.0.1:11434).
"""

from __future__ import annotations

import hmac
import os
import sys
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

ROOT = Path(__file__).resolve().parents[1]
ALLOWED = {("GET", "/api/tags"), ("GET", "/api/version"), ("POST", "/api/chat"), ("POST", "/api/generate"), ("POST", "/api/show")}
MAX_BODY = 4_000_000
MIN_TOKEN = 24


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(ROOT / ".env", override=False)


_load_env()
TOKEN = os.environ.get("SS_LLM_GATEWAY_TOKEN", "").strip()
PORT = int(os.environ.get("SS_LLM_GATEWAY_PORT", "11500"))
UPSTREAM = os.environ.get("OLLAMA_LOCAL_URL", "http://127.0.0.1:11434").rstrip("/")

_failures: deque[float] = deque()  # global: requests arrive through the Funnel, so there is no meaningful client address


def _deny(status: int, msg: str) -> JSONResponse:
    return JSONResponse({"error": msg}, status_code=status)


async def proxy(request: Request) -> Response:
    now = time.monotonic()
    while _failures and now - _failures[0] > 300:
        _failures.popleft()
    if len(_failures) >= 30:
        return _deny(429, "too many failed attempts")
    scheme, _, given = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(given.strip().encode(), TOKEN.encode()):
        _failures.append(now)
        return _deny(401, "unauthorized")
    if (request.method, request.url.path) not in ALLOWED:
        return _deny(404, "not available through this gateway")
    body = await request.body()
    if len(body) > MAX_BODY:
        return _deny(413, "request too large")
    client: httpx.AsyncClient = request.app.state.client
    upstream = client.build_request(request.method, UPSTREAM + request.url.path, content=body,
                                    headers={"content-type": request.headers.get("content-type", "application/json")})
    try:
        r = await client.send(upstream, stream=True)
    except httpx.HTTPError:
        return _deny(502, "Ollama is not reachable on this laptop")

    async def relay():
        try:
            async for chunk in r.aiter_raw():
                yield chunk
        finally:
            await r.aclose()

    return StreamingResponse(relay(), status_code=r.status_code, media_type=r.headers.get("content-type"))


@asynccontextmanager
async def lifespan(app: Starlette):
    app.state.client = httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=5.0))
    yield
    await app.state.client.aclose()


app = Starlette(routes=[Route("/{path:path}", proxy, methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"])], lifespan=lifespan)

if __name__ == "__main__":
    if len(TOKEN) < MIN_TOKEN:
        sys.exit(f"SS_LLM_GATEWAY_TOKEN must be set (at least {MIN_TOKEN} characters) in the environment or in {ROOT / '.env'}")
    print(f"LLM gateway: 127.0.0.1:{PORT} -> {UPSTREAM} (password required; Ollama itself stays private)")
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning", access_log=False)
