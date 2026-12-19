"""The administrator's LLM switch: when off, no request of any kind reaches the model; the admin API is password-protected."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agents.config import AgentConfig
from app.agents.llm import LLMError, LLMUnavailable, OllamaLLM, build_llm, llm_status
from app.api import admin
from app.core.errors import ApiError
from app.core.settings import ADMIN_TOKEN_MIN_LENGTH
from app.core.llm_switch import switch

CFG = AgentConfig(ollama_base_url="http://127.0.0.1:9")
TOKEN = "correct-horse-battery-staple"


@pytest.fixture(autouse=True)
def _restore_switch():
    switch.configure_default(True)
    admin.throttle._fails.clear()
    yield
    switch.configure_default(True)
    admin.throttle._fails.clear()


@pytest.fixture
def no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("a request was sent to the LLM while the switch is off")
    monkeypatch.setattr(httpx, "get", boom)
    monkeypatch.setattr(httpx, "post", boom)


def test_status_sends_no_probe_when_off(no_network):
    switch.set(False)
    st = llm_status(CFG)
    assert st["status"] == "disabled" and st["reachable"] is False
    assert "switched off by the administrator" in st["detail"]


def test_status_probes_when_on(monkeypatch):
    calls = []
    def fake_get(url, timeout, headers=None):
        calls.append((url, headers))
        raise httpx.ConnectError("down")
    monkeypatch.setattr(httpx, "get", fake_get)
    st = llm_status(CFG)
    assert st["status"] == "unreachable" and "127.0.0.1:9" in st["detail"]
    assert calls == [("http://127.0.0.1:9/api/tags", {})]


def test_remote_model_gets_token_and_url_is_hidden(monkeypatch):
    cfg = AgentConfig(ollama_base_url="https://laptop.example.ts.net", ollama_auth_token="s3cret-gateway-token", expose_llm_url=False)
    seen = {}
    def fake_get(url, timeout, headers=None):
        seen["headers"] = headers
        raise httpx.ConnectError("down")
    monkeypatch.setattr(httpx, "get", fake_get)
    st = llm_status(cfg)
    assert seen["headers"] == {"Authorization": "Bearer s3cret-gateway-token"}
    blob = repr(st) + repr(cfg.public()) + repr(cfg)
    assert "laptop.example" not in blob and "s3cret" not in blob
    assert OllamaLLM(cfg)._client(None)._client._client.headers["authorization"] == "Bearer s3cret-gateway-token"


def test_hosted_database_urls_use_psycopg3():
    from app.core.settings import Settings
    for raw in ("postgres://u:p@h/db?sslmode=require", "postgresql://u:p@h/db?sslmode=require"):
        assert Settings(database_url=raw).database_url == "postgresql+psycopg://u:p@h/db?sslmode=require"
    assert Settings(database_url="postgresql+psycopg://u:p@h/db").database_url == "postgresql+psycopg://u:p@h/db"


def test_live_mode_refused_when_off(no_network):
    switch.set(False)
    with pytest.raises(LLMUnavailable, match="switched off"):
        build_llm(CFG)


def test_generation_blocked_mid_run(no_network):
    llm = OllamaLLM(CFG)
    llm._client = lambda schema: (_ for _ in ()).throw(AssertionError("model client used while switch is off"))
    switch.set(False)
    with pytest.raises(LLMError, match="switched off"):
        llm.generate_json("system", "user")


def test_switch_state_reports_source():
    assert switch.state() == {"enabled": True, "changed_at": None, "source": "default"}
    switch.set(False)
    s = switch.state()
    assert s["enabled"] is False and s["source"] == "stored" and s["changed_at"]


# ---------------------------------------------------------------------------------------------------- admin authentication
def _app(token: str) -> TestClient:
    app = FastAPI()

    class S:
        admin_token = token
        admin_enabled = len(token.strip()) >= ADMIN_TOKEN_MIN_LENGTH

    app.state.settings = S()

    @app.exception_handler(ApiError)
    async def _h(_, ex: ApiError):
        from fastapi.responses import JSONResponse
        return JSONResponse(ex.body(), status_code=ex.status)

    app.include_router(admin.router)
    return TestClient(app)


def test_admin_disabled_without_token():
    r = _app("").get("/api/v1/admin/session", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "admin_disabled"


def test_admin_disabled_with_short_token():
    assert _app("short").get("/api/v1/admin/session", headers={"Authorization": "Bearer short"}).status_code == 403


def test_admin_rejects_wrong_or_missing_password():
    c = _app(TOKEN)
    assert c.get("/api/v1/admin/session").status_code == 401
    assert c.get("/api/v1/admin/session", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.get("/api/v1/admin/session", headers={"Authorization": f"Basic {TOKEN}"}).status_code == 401


def test_admin_accepts_correct_password():
    r = _app(TOKEN).get("/api/v1/admin/session", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200 and r.json() == {"ok": True}


def test_admin_throttles_repeated_failures():
    c = _app(TOKEN)
    for _ in range(admin.MAX_FAILURES):
        assert c.get("/api/v1/admin/session", headers={"Authorization": "Bearer wrong"}).status_code == 401
    # even the right password is refused while the client is locked out
    r = c.get("/api/v1/admin/session", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 429 and r.json()["error"]["code"] == "too_many_attempts"


def test_base_url_tolerates_pasted_whitespace(monkeypatch):
    monkeypatch.setenv("OLLAMA_BASE_URL", "  https://laptop.example.ts.net/\r\n")
    assert AgentConfig.from_env().ollama_base_url == "https://laptop.example.ts.net"
