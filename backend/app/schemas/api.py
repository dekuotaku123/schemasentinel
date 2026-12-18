"""Request / response models of the public API (versioned under /api/v1)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

NAME = Field(min_length=1, max_length=200)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InlineFile(Strict):
    filename: str = Field(min_length=1, max_length=200)
    content: str = Field(max_length=2_000_000)


class GitDiffRef(Strict):
    base_ref: str = Field(min_length=1, max_length=120)
    head_ref: str = Field(min_length=1, max_length=120)


class AnalysisCreate(Strict):
    name: str = NAME
    repository_path: str | None = Field(default=None, max_length=1024, description="local directory below one of the configured repository roots")
    exclude_patterns: list[str] = Field(default_factory=list, max_length=100)
    baseline_sql: str | None = Field(default=None, description="schema-only SQL of the current database (e.g. pg_dump --schema-only)")
    synthetic_sql: str | None = Field(default=None, description="optional synthetic fixture data (INSERT statements) for the sandbox; never production data")
    migrations: list[InlineFile] = Field(default_factory=list, max_length=100)
    pg_major: int | None = Field(default=None, ge=9, le=30)
    baseline_revision: str | None = Field(default=None, max_length=200)
    mode: Literal["deterministic", "live"] | None = None
    max_rounds: int | None = Field(default=None, ge=1, le=10)
    max_operations: int | None = Field(default=None, ge=1, le=100)

    @field_validator("exclude_patterns")
    @classmethod
    def _pat(cls, v: list[str]) -> list[str]:
        if any(len(p) > 200 or "\x00" in p for p in v):
            raise ValueError("invalid exclude pattern")
        return v


class MigrationsAdd(Strict):
    files: list[InlineFile] = Field(default_factory=list, max_length=100)
    repository_files: list[str] = Field(default_factory=list, max_length=100, description="paths relative to the analysis repository, in order")
    git_diff: GitDiffRef | None = None


class SqlBody(Strict):
    sql: str


class InvestigateBody(Strict):
    mode: Literal["deterministic", "live"] | None = None


class CompatibilityBody(Strict):
    pass


class Page(BaseModel):
    items: list[Any]
    total: int
    limit: int
    offset: int


class JobOut(BaseModel):
    id: uuid.UUID
    analysis_id: uuid.UUID
    kind: str
    status: str
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    overdue: bool = False
    result: dict | None = None
    error: str | None = None


class AnalysisOut(BaseModel):
    id: uuid.UUID
    name: str
    status: str
    mode: str | None = None
    repository_path: str | None = None
    pg_major: int | None = None
    overall_severity: str | None = None
    overall_score: int | None = None
    report_source: str | None = None
    error: str | None = None
    created_at: datetime
    updated_at: datetime
    migration_count: int = 0
    finding_counts: dict[str, int] = Field(default_factory=dict)
    stages: dict[str, bool] = Field(default_factory=dict)
    jobs: list[JobOut] = Field(default_factory=list)
