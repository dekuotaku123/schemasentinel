"""LLM access for the optional *live* mode.

The LLM is only ever asked for JSON that is validated by the caller against a closed schema.  It never receives tools it can
call directly and never produces SQL that is executed.  `FakeLLM` is used by the tests; `OllamaLLM` talks to a local Ollama.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx
from pydantic import ValidationError

from app.agents.config import AgentConfig
from app.core.llm_switch import DISABLED_DETAIL, llm_enabled


class LLMError(Exception):
    """The model was unreachable or did not return usable output (after retries)."""


class LLMUnavailable(LLMError):
    """Live mode was requested but the local model cannot be used."""


class LLM(Protocol):
    name: str

    def generate_json(self, system: str, user: str, *, schema: dict | None = None) -> dict: ...


_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)


def extract_json(text: str) -> dict:
    """Parse a JSON object from model output (tolerates <think> blocks and code fences)."""
    t = _THINK.sub("", text or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", t).strip()
    try:
        v = json.loads(t)
    except json.JSONDecodeError:
        a, b = t.find("{"), t.rfind("}")
        if a < 0 or b <= a:
            raise LLMError("model output is not JSON") from None
        try:
            v = json.loads(t[a:b + 1])
        except json.JSONDecodeError as ex:
            raise LLMError(f"model output is not valid JSON: {ex.msg}") from None
    if not isinstance(v, dict):
        raise LLMError("model output is not a JSON object")
    return v


class OllamaLLM:
    """ChatOllama (langchain-ollama) wrapper that requests JSON constrained by a schema."""

    def __init__(self, cfg: AgentConfig):
        from langchain_ollama import ChatOllama

        self.cfg = cfg
        self.name = f"ollama:{cfg.ollama_model}"
        self._cls = ChatOllama
        self._cache: dict[str, Any] = {}

    def _client(self, schema: dict | None):
        key = json.dumps(schema, sort_keys=True) if schema else "json"
        if key not in self._cache:
            self._cache[key] = self._cls(
                model=self.cfg.ollama_model, base_url=self.cfg.ollama_base_url, num_ctx=self.cfg.ollama_num_ctx,
                temperature=self.cfg.ollama_temperature, format=schema or "json",
                client_kwargs={"timeout": self.cfg.ollama_timeout_seconds, "headers": self.cfg.ollama_headers})
        return self._cache[key]

    def generate_json(self, system: str, user: str, *, schema: dict | None = None) -> dict:
        if not llm_enabled():  # checked before every request, so switching off takes effect mid-run too
            raise LLMError("LLM requests were switched off by the administrator")
        try:
            msg = self._client(schema).invoke([("system", system), ("human", user)])
        except Exception as ex:  # noqa: BLE001 - network/model errors are reported, never leaked as stack traces
            raise LLMError(f"ollama call failed: {type(ex).__name__}") from None
        content = msg.content if isinstance(msg.content, str) else json.dumps(msg.content)
        return extract_json(content)


@dataclass
class FakeLLM:
    """Scripted model for tests.  `responses` are consumed in order; a callable receives (system, user)."""

    responses: list[Any] = field(default_factory=list)
    handler: Callable[[str, str], Any] | None = None
    name: str = "fake-llm"
    calls: list[dict] = field(default_factory=list)

    def generate_json(self, system: str, user: str, *, schema: dict | None = None) -> dict:
        self.calls.append({"system": system, "user": user, "schema": schema})
        out = self.handler(system, user) if self.handler else (self.responses.pop(0) if self.responses else None)
        if isinstance(out, Exception):
            raise out
        if out is None:
            raise LLMError("fake llm has no response")
        if isinstance(out, str):
            return extract_json(out)
        return out


@dataclass
class LLMTracker:
    """Wraps an LLM: retries with an error hint, validates via a caller-supplied function, records every call."""

    llm: LLM
    retries: int = 2
    calls: int = 0
    failures: int = 0
    events: list[dict] = field(default_factory=list)

    def ask(self, purpose: str, system: str, user: str, validate: Callable[[dict], Any], *, schema: dict | None = None) -> Any:
        err = ""
        for attempt in range(self.retries + 1):
            self.calls += 1
            prompt = user if not err else f"{user}\n\nYour previous reply was rejected: {err}. Reply with corrected JSON only."
            try:
                raw = self.llm.generate_json(system, prompt, schema=schema)
                out = validate(raw)
                self.events.append({"purpose": purpose, "attempt": attempt + 1, "ok": True})
                return out
            except LLMError as ex:
                err = str(ex)[:160]
            except ValidationError:
                err = "output does not match the required JSON schema"
            except (ValueError, TypeError, KeyError) as ex:  # raised by our own validators: the message is ours, safe to echo back
                err = str(ex)[:160] or type(ex).__name__
            self.failures += 1
            self.events.append({"purpose": purpose, "attempt": attempt + 1, "ok": False, "error": err})
        raise LLMError(f"{purpose}: no valid model output after {self.retries + 1} attempts ({err})")


def llm_status(cfg: AgentConfig, timeout: float = 3.0) -> dict:
    """Honest availability report for the local model.  Never raises."""
    base = {"provider": cfg.llm_provider, "base_url": cfg.display_base_url, "model": cfg.ollama_model, "configured_mode": cfg.agent_mode,
            "pull_command": f"ollama pull {cfg.ollama_model}"}
    if not llm_enabled():  # no probe is sent either
        return {**base, "status": "disabled", "reachable": False, "model_installed": False, "detail": DISABLED_DETAIL}
    if cfg.llm_provider != "ollama":
        return {**base, "status": "unsupported_provider", "reachable": False, "model_installed": False,
                "detail": f"provider '{cfg.llm_provider}' is not supported (only 'ollama')"}
    try:
        r = httpx.get(f"{cfg.ollama_base_url}/api/tags", timeout=timeout, headers=cfg.ollama_headers)
        r.raise_for_status()
        names = [m.get("name", "") for m in r.json().get("models", [])]
    except Exception as ex:  # noqa: BLE001
        where = f" at {cfg.ollama_base_url}" if cfg.expose_llm_url else ""
        return {**base, "status": "unreachable", "reachable": False, "model_installed": False,
                "detail": f"Ollama is not reachable{where} ({type(ex).__name__}). Deterministic mode still works."}
    want = cfg.ollama_model
    installed = want in names or (":" not in want and f"{want}:latest" in names)
    if not installed:
        return {**base, "status": "model_missing", "reachable": True, "model_installed": False, "installed_models": names[:30],
                "detail": f"Ollama is running but model '{want}' is not installed. Run: ollama pull {want}"}
    return {**base, "status": "ready", "reachable": True, "model_installed": True, "installed_models": names[:30], "detail": "model available"}


def build_llm(cfg: AgentConfig) -> LLM:
    """Create the live-mode LLM, or raise LLMUnavailable (never silently falling back to another mode)."""
    st = llm_status(cfg)
    if st["status"] != "ready":
        raise LLMUnavailable(st["detail"])
    return OllamaLLM(cfg)
