"""Agent configuration, read from environment variables (see .env.example). No secrets live here."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

MODES = ("deterministic", "live")


def _int(name: str, default: int, lo: int, hi: int) -> int:
    try:
        v = int(os.environ.get(name, default))
    except ValueError:
        v = default
    return max(lo, min(hi, v))


def _float(name: str, default: float, lo: float, hi: float) -> float:
    try:
        v = float(os.environ.get(name, default))
    except ValueError:
        v = default
    return max(lo, min(hi, v))


@dataclass(frozen=True)
class AgentConfig:
    llm_provider: str = "ollama"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3.5:4b"
    ollama_num_ctx: int = 8192
    ollama_temperature: float = 0.0
    ollama_timeout_seconds: int = 120
    llm_retries: int = 2
    agent_mode: str = "live"  # default mode requested by configuration; a run may request another one explicitly
    max_investigation_rounds: int = 3
    max_diagnostic_operations: int = 15
    max_migration_bytes: int = 2_000_000
    max_migration_files: int = 200
    allow_sandbox: bool = True
    sandbox_backend: str = "local"
    repo_roots: tuple[str, ...] = field(default_factory=tuple)  # when non-empty, repository paths must live under one of these

    @classmethod
    def from_env(cls) -> AgentConfig:
        mode = os.environ.get("AGENT_MODE", "live").strip().lower()
        roots = tuple(p for p in os.environ.get("SS_REPO_ROOTS", "").split(os.pathsep) if p)
        return cls(
            llm_provider=os.environ.get("LLM_PROVIDER", "ollama").strip().lower(),
            ollama_base_url=os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/"),
            ollama_model=os.environ.get("OLLAMA_MODEL", "qwen3.5:4b"),
            ollama_num_ctx=_int("OLLAMA_NUM_CTX", 8192, 1024, 131072),
            ollama_temperature=_float("OLLAMA_TEMPERATURE", 0.0, 0.0, 2.0),
            ollama_timeout_seconds=_int("OLLAMA_TIMEOUT_SECONDS", 120, 5, 1800),
            llm_retries=_int("LLM_RETRIES", 2, 0, 5),
            agent_mode=mode if mode in MODES else "live",
            max_investigation_rounds=_int("SS_MAX_INVESTIGATION_ROUNDS", 3, 1, 10),
            max_diagnostic_operations=_int("SS_MAX_DIAGNOSTIC_OPERATIONS", 15, 1, 100),
            allow_sandbox=os.environ.get("SS_ALLOW_SANDBOX", "1") not in ("0", "false", "False"),
            sandbox_backend=os.environ.get("SS_SANDBOX_BACKEND", "local"),
            repo_roots=roots,
        )

    def public(self) -> dict:
        """Safe-to-expose view (no secrets exist in this config, but keep the exposure explicit)."""
        return {"llm_provider": self.llm_provider, "ollama_base_url": self.ollama_base_url, "ollama_model": self.ollama_model,
                "ollama_num_ctx": self.ollama_num_ctx, "ollama_temperature": self.ollama_temperature,
                "ollama_timeout_seconds": self.ollama_timeout_seconds, "llm_retries": self.llm_retries, "agent_mode": self.agent_mode,
                "max_investigation_rounds": self.max_investigation_rounds, "max_diagnostic_operations": self.max_diagnostic_operations}
