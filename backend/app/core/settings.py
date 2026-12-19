"""Application settings (environment / .env).  There are no default credentials: DATABASE_URL must be provided."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]
ADMIN_TOKEN_MIN_LENGTH = 12


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore", populate_by_name=True)

    database_url: str = Field(..., description="SQLAlchemy URL of the application database (PostgreSQL)")
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    repo_roots_raw: str = Field(default="", validation_alias="SS_REPO_ROOTS")  # os.pathsep separated; default = the bundled demo repository
    max_upload_bytes: int = 2_000_000
    max_request_files: int = 100
    job_workers: int = 2
    job_queue_max: int = 20
    job_timeout_seconds: int = 900
    git_timeout_seconds: int = 20
    default_page_size: int = 50
    max_page_size: int = 200
    log_level: str = "INFO"
    frontend_dist: str = Field(default="", validation_alias="SS_FRONTEND_DIST")  # built UI to serve; default = <repo>/frontend/dist when present
    # Admin panel. Empty = the admin API is disabled. Must be at least ADMIN_TOKEN_MIN_LENGTH characters to be accepted.
    admin_token: str = Field(default="", validation_alias="SS_ADMIN_TOKEN", repr=False)
    # Initial LLM switch position until an administrator changes it (the change is stored and wins afterwards).
    llm_enabled_default: bool = Field(default=True, validation_alias="SS_LLM_ENABLED")

    @field_validator("database_url")
    @classmethod
    def _pg(cls, v: str) -> str:
        v = v.strip()
        # Hosted providers (Neon, Render, Heroku-style) hand out postgres:// or postgresql:// URLs; use the installed psycopg 3 driver.
        for prefix in ("postgres://", "postgresql://"):
            if v.startswith(prefix):
                v = "postgresql+psycopg://" + v[len(prefix):]
        if not v.startswith("postgresql"):
            raise ValueError("DATABASE_URL must be a PostgreSQL URL (postgresql+psycopg://...)")
        return v

    @property
    def repo_roots(self) -> list[Path]:
        raw = [p for p in self.repo_roots_raw.split(os.pathsep) if p.strip()]
        roots = [Path(p).expanduser().resolve() for p in raw] or [(REPO_ROOT / "demo-repository").resolve()]
        return roots

    @property
    def frontend_path(self) -> Path | None:
        d = Path(self.frontend_dist).expanduser().resolve() if self.frontend_dist.strip() else (REPO_ROOT / "frontend" / "dist")
        return d if (d / "index.html").is_file() else None

    @property
    def admin_enabled(self) -> bool:
        return len(self.admin_token.strip()) >= ADMIN_TOKEN_MIN_LENGTH

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


def load_env_file(path: str | Path = ".env") -> bool:
    """Export the values of a local `.env` file to the process environment (existing variables win).

    `Settings` reads `.env` itself, but the agent, sandbox and Ollama settings are read from `os.environ`, so without this a value
    set only in `.env` (for example OLLAMA_MODEL or AGENT_MODE) would be silently ignored."""
    from dotenv import load_dotenv

    p = Path(path)
    return bool(p.is_file() and load_dotenv(p, override=False))


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
