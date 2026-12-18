"""Typed agent state (Pydantic).  Heavy analysis objects are kept as-is; `to_persistable()` yields a JSON-safe snapshot."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.analysis.dependencies.models import RepoAnalysis
from app.analysis.parser.operations import ParsedMigration
from app.analysis.parser.sequence import SequenceReport
from app.analysis.schema.changes import SchemaChange
from app.analysis.schema.model import SchemaModel
from app.risk.models import Finding

ExecutionStatus = Literal["PENDING", "RUNNING", "COMPLETED", "COMPLETED_WITH_LIMITATIONS", "FAILED", "REJECTED_INPUT", "LLM_UNAVAILABLE"]


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class MigrationFile(BaseModel):
    filename: str
    content: str
    kind: Literal["sql", "alembic"] | None = None


class ToolExecution(BaseModel):
    seq: int
    tool: str
    args: dict = Field(default_factory=dict)
    requested_by: Literal["system", "deterministic-planner", "llm-planner"]
    round: int = 0
    status: Literal["OK", "ERROR", "REJECTED", "SKIPPED"] = "OK"
    counted: bool = False  # counted against the diagnostic-operation budget
    started_at: str = ""
    duration_ms: float = 0.0
    summary: str = ""
    error: str | None = None


class PlannedCall(BaseModel):
    tool: str
    reason: str = ""
    requested_by: Literal["deterministic-planner", "llm-planner"] = "deterministic-planner"


class AgentState(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    analysis_id: str = Field(default_factory=lambda: "A-" + uuid.uuid4().hex[:12])
    repository_path: str | None = None
    migration_files: list[MigrationFile] = Field(default_factory=list)
    baseline_sql: str | None = None
    baseline_revision: str | None = None
    synthetic_sql: str | None = None
    pg_major: int | None = None
    repo_exclude: list[str] = Field(default_factory=list)

    baseline_schema: SchemaModel | None = None
    migration_sequence: SequenceReport | None = None
    parsed_statements: list[ParsedMigration] = Field(default_factory=list)
    schema_changes: list[SchemaChange] = Field(default_factory=list)
    proposed_schema: SchemaModel | None = None
    application_dependencies: RepoAnalysis | None = None
    candidate_risks: list[Finding] = Field(default_factory=list)
    verified_findings: list[Finding] = Field(default_factory=list)
    unresolved_findings: list[Finding] = Field(default_factory=list)
    tool_execution_history: list[ToolExecution] = Field(default_factory=list)
    compatibility_results: Any = None  # SandboxResult
    final_report: dict | None = None
    execution_status: ExecutionStatus = "PENDING"

    # orchestration
    mode: Literal["deterministic", "live"] = "deterministic"
    round: int = 0
    ops_used: int = 0
    max_rounds: int = 3
    max_ops: int = 15
    plan: list[PlannedCall] = Field(default_factory=list)
    planner_log: list[dict] = Field(default_factory=list)
    stop_reason: str | None = None
    errors: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    node_trace: list[str] = Field(default_factory=list)
    mode_events: list[str] = Field(default_factory=list)  # every place the LLM was (not) used, stated explicitly in the report
    priority_order: list[str] = Field(default_factory=list)  # finding ids; ordering hint only, never changes severity

    # internals shared between tools (not persisted)
    evolution: Any = None
    risk_dirty: bool = False
    compat_applied: bool = False
    risk_report: Any = None
    risk_context: Any = None
    history_report: dict | None = None
    recommendations: list[dict] = Field(default_factory=list)
    compat_summary: dict | None = None
    discarded_findings: list[dict] = Field(default_factory=list)
    validation_log: list[dict] = Field(default_factory=list)

    def executed_tools(self) -> set[str]:
        return {t.tool for t in self.tool_execution_history if t.status == "OK"}

    def to_persistable(self) -> dict:
        """JSON-safe snapshot of the important state (no source code of the user's repository, no raw SQL beyond statements)."""
        return {
            "analysis_id": self.analysis_id, "execution_status": self.execution_status, "mode": self.mode, "round": self.round,
            "ops_used": self.ops_used, "max_rounds": self.max_rounds, "max_ops": self.max_ops, "stop_reason": self.stop_reason,
            "repository_path": self.repository_path, "migration_files": [m.filename for m in self.migration_files],
            "parsed_statement_count": sum(len(m.statements) for m in self.parsed_statements),
            "schema_change_count": len(self.schema_changes),
            "candidate_risk_ids": [f.finding_id for f in self.candidate_risks],
            "verified_finding_ids": [f.finding_id for f in self.verified_findings],
            "unresolved_finding_ids": [f.finding_id for f in self.unresolved_findings],
            "tool_execution_history": [t.model_dump() for t in self.tool_execution_history],
            "node_trace": list(self.node_trace), "mode_events": list(self.mode_events), "errors": list(self.errors), "notes": list(self.notes),
        }
