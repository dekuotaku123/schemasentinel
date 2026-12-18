"""Structured finding / evidence records produced by the risk engine."""

from __future__ import annotations

import hashlib
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class Severity(str, Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    INFORMATIONAL = "INFORMATIONAL"
    UNVERIFIED = "UNVERIFIED"

    @property
    def rank(self) -> int:
        return {"CRITICAL": 5, "HIGH": 4, "MEDIUM": 3, "UNVERIFIED": 2, "LOW": 1, "INFORMATIONAL": 0}[self.value]


EvidenceType = Literal["SQL_STATEMENT", "SCHEMA_OBJECT", "CODE_REFERENCE", "DATABASE_EXECUTION", "COMPATIBILITY_TEST", "STATIC_ANALYSIS",
                       "MIGRATION_HISTORY"]
VerificationStatus = Literal["STATICALLY_DETERMINED", "EXECUTION_VERIFIED", "SYNTHETIC_DATA_VERIFIED", "DATA_VERIFIED", "INFERRED", "UNVERIFIED"]
CompatibilityStatus = Literal["NOT_TESTED", "INCOMPATIBLE", "COMPATIBLE", "UNVERIFIED"]


class Evidence(BaseModel):
    evidence_id: str = ""
    type: EvidenceType
    reference: str  # file path, or "database:<role>" for DATABASE_EXECUTION
    line: int | None = None
    statement: str | None = None  # SQL statement or code snippet (bounded)
    schema_object: str | None = None
    verification_result: str = "STATIC"  # STATIC | VERIFIED | REFUTED | NOT_RUN
    detail: str = ""
    finding_id: str | None = None
    extra: dict = Field(default_factory=dict)

    def finalize(self) -> Evidence:
        if not self.evidence_id:
            h = hashlib.sha1(f"{self.type}|{self.reference}|{self.line}|{(self.statement or '')[:120]}|{self.schema_object}|{self.detail}".encode()
                             ).hexdigest()[:10]
            self.evidence_id = f"EV-{h}"
        return self


class AffectedCode(BaseModel):
    file: str
    line: int
    function: str | None = None
    function_id: str | None = None
    dependency_id: str | None = None
    query_source: str | None = None
    confidence: str = "DIRECT"
    snippet: str = ""
    transitive_callers: list[str] = Field(default_factory=list)


class Recommendation(BaseModel):
    summary: str
    steps: list[dict] = Field(default_factory=list)  # {phase, title, detail, sql?, deploy_order?}
    rollback_notes: list[str] = Field(default_factory=list)
    safer_sql: list[str] = Field(default_factory=list)  # never destructive


class ScoreFactor(BaseModel):
    name: str
    points: int
    reason: str


class Finding(BaseModel):
    finding_id: str = ""
    analysis_id: str | None = None
    rule_id: str
    rule_name: str
    severity: Severity
    risk_category: str
    schema_object: str
    description: str
    evidence: list[Evidence] = Field(default_factory=list)
    affected_code: list[AffectedCode] = Field(default_factory=list)
    affected_files: list[str] = Field(default_factory=list)
    affected_functions: list[str] = Field(default_factory=list)
    source_locations: list[str] = Field(default_factory=list)  # "file:line"
    compatibility_status: CompatibilityStatus = "NOT_TESTED"
    recommendation: Recommendation | None = None
    verification_status: VerificationStatus = "STATICALLY_DETERMINED"
    migration_file: str | None = None
    statement_index: int | None = None
    line: int | None = None
    severity_reason: str = ""
    score: int = 0
    score_factors: list[ScoreFactor] = Field(default_factory=list)
    unverified_conditions: list[str] = Field(default_factory=list)  # what could not be established

    def finalize(self) -> Finding:
        self.affected_files = sorted({c.file for c in self.affected_code})
        self.affected_functions = sorted({c.function_id or c.function or "" for c in self.affected_code if c.function or c.function_id})
        self.source_locations = sorted({f"{c.file}:{c.line}" for c in self.affected_code})
        if not self.finding_id:
            h = hashlib.sha1(f"{self.rule_id}|{self.schema_object}|{self.migration_file}|{self.statement_index}|{self.description[:80]}".encode()
                             ).hexdigest()[:10]
            self.finding_id = f"F-{self.rule_id}-{h}"
        for e in self.evidence:
            e.finding_id = self.finding_id
            e.finalize()
        return self
