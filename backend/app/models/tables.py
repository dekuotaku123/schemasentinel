"""SQLAlchemy models for the 14 persistence tables (plus `jobs`).  Large source text is never stored for repositories: only metadata and
references.  Migration files (user-submitted) and the baseline schema SQL are stored so an analysis can be reproduced."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, Json, UTCDateTime, new_id, utcnow

ANALYSIS_STATUSES = ("CREATED", "PARSED", "DEPENDENCIES_ANALYZED", "ASSESSED", "TESTED", "INVESTIGATED", "FAILED")
JOB_STATUSES = ("QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "TIMED_OUT")
SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "INFORMATIONAL", "UNVERIFIED")


def _pk() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid, primary_key=True, default=new_id)


def _ts() -> Mapped[datetime]:
    return mapped_column(UTCDateTime, default=utcnow, nullable=False)


class Repository(Base):
    __tablename__ = "repositories"
    id: Mapped[uuid.UUID] = _pk()
    path: Mapped[str] = mapped_column(String(1024), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    exclude_patterns: Mapped[list] = mapped_column(Json, default=list)
    file_summary: Mapped[dict] = mapped_column(Json, default=dict)
    created_at: Mapped[datetime] = _ts()
    last_scanned_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Analysis(Base):
    __tablename__ = "analyses"
    id: Mapped[uuid.UUID] = _pk()
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="CREATED")
    mode: Mapped[str | None] = mapped_column(String(16))  # mode of the latest agent investigation
    repository_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("repositories.id", ondelete="SET NULL"))
    pg_major: Mapped[int | None] = mapped_column(Integer)
    baseline_revision: Mapped[str | None] = mapped_column(String(200))
    options: Mapped[dict] = mapped_column(Json, default=dict)
    static_state: Mapped[dict | None] = mapped_column(Json)  # {changes, issues, sequence} from the last parse
    dependency_graph: Mapped[dict | None] = mapped_column(Json)  # RepoAnalysis dump (metadata + references only, no source files)
    overall_severity: Mapped[str | None] = mapped_column(String(16))
    overall_score: Mapped[int | None] = mapped_column(Integer)
    report: Mapped[dict | None] = mapped_column(Json)  # latest completed report
    report_source: Mapped[str | None] = mapped_column(String(16))  # static | compatibility | agent
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow, nullable=False)

    repository: Mapped[Repository | None] = relationship()
    migrations: Mapped[list[Migration]] = relationship(back_populates="analysis", cascade="all, delete-orphan", order_by="Migration.ordinal")
    __table_args__ = (CheckConstraint("status in ('CREATED','PARSED','DEPENDENCIES_ANALYZED','ASSESSED','TESTED','INVESTIGATED','FAILED')", name="status"),
                      Index("ix_analyses_created_at", "created_at"), Index("ix_analyses_status", "status"))


class Migration(Base):
    __tablename__ = "migrations"
    id: Mapped[uuid.UUID] = _pk()
    analysis_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    kind: Mapped[str | None] = mapped_column(String(16))
    identifier: Mapped[str | None] = mapped_column(String(255))
    parent_identifier: Mapped[str | None] = mapped_column(String(255))
    source: Mapped[str] = mapped_column(String(24), default="upload")  # upload | inline | repository | git_diff
    sha256: Mapped[str | None] = mapped_column(String(64))
    content: Mapped[str] = mapped_column(Text, nullable=False)
    statement_count: Mapped[int | None] = mapped_column(Integer)
    affected_tables: Mapped[list] = mapped_column(Json, default=list)
    errors: Mapped[list] = mapped_column(Json, default=list)
    unsupported: Mapped[list] = mapped_column(Json, default=list)
    created_at: Mapped[datetime] = _ts()
    analysis: Mapped[Analysis] = relationship(back_populates="migrations")
    statements: Mapped[list[MigrationStatement]] = relationship(back_populates="migration", cascade="all, delete-orphan",
                                                                  order_by="MigrationStatement.idx")
    __table_args__ = (UniqueConstraint("analysis_id", "ordinal", name="uq_migrations_analysis_ordinal"),
                      UniqueConstraint("analysis_id", "filename", name="uq_migrations_analysis_filename"))


class MigrationStatement(Base):
    __tablename__ = "migration_statements"
    id: Mapped[uuid.UUID] = _pk()
    migration_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("migrations.id", ondelete="CASCADE"), nullable=False)
    analysis_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False)
    idx: Mapped[int] = mapped_column(Integer, nullable=False)
    line_start: Mapped[int | None] = mapped_column(Integer)
    line_end: Mapped[int | None] = mapped_column(Integer)
    operation: Mapped[str | None] = mapped_column(String(64))
    parse_status: Mapped[str | None] = mapped_column(String(24))
    sql: Mapped[str] = mapped_column(Text, nullable=False)
    objects: Mapped[dict] = mapped_column(Json, default=dict)
    migration: Mapped[Migration] = relationship(back_populates="statements")
    __table_args__ = (Index("ix_migration_statements_analysis", "analysis_id", "idx"),)


class SchemaSnapshot(Base):
    __tablename__ = "schemas"
    id: Mapped[uuid.UUID] = _pk()
    analysis_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)  # BASELINE | PROPOSED | SANDBOX_BEFORE | SANDBOX_AFTER | SYNTHETIC_DATA
    source: Mapped[str | None] = mapped_column(String(24))
    sql_text: Mapped[str | None] = mapped_column(Text)  # BASELINE / SYNTHETIC_DATA: the SQL text supplied by the user
    model: Mapped[dict | None] = mapped_column(Json)
    created_at: Mapped[datetime] = _ts()
    objects: Mapped[list[SchemaObject]] = relationship(cascade="all, delete-orphan")
    __table_args__ = (UniqueConstraint("analysis_id", "kind", name="uq_schemas_analysis_kind"),
                      CheckConstraint("kind in ('BASELINE','PROPOSED','SANDBOX_BEFORE','SANDBOX_AFTER','SYNTHETIC_DATA')", name="kind"))


class SchemaObject(Base):
    __tablename__ = "schema_objects"
    id: Mapped[uuid.UUID] = _pk()
    schema_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schemas.id", ondelete="CASCADE"), nullable=False)
    analysis_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False)
    object_type: Mapped[str] = mapped_column(String(24), nullable=False)  # TABLE | COLUMN | CONSTRAINT | INDEX | ENUM | VIEW | SEQUENCE
    qname: Mapped[str] = mapped_column(String(400), nullable=False)
    parent_qname: Mapped[str | None] = mapped_column(String(400))
    definition: Mapped[dict] = mapped_column(Json, default=dict)
    __table_args__ = (Index("ix_schema_objects_schema", "schema_id", "object_type", "qname"),)


class CodeFile(Base):
    __tablename__ = "code_files"
    id: Mapped[uuid.UUID] = _pk()
    analysis_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False)
    path: Mapped[str] = mapped_column(String(1024), nullable=False)
    sha256: Mapped[str | None] = mapped_column(String(64))
    size: Mapped[int | None] = mapped_column(BigInteger)
    parse_status: Mapped[str | None] = mapped_column(String(24))
    __table_args__ = (UniqueConstraint("analysis_id", "path", name="uq_code_files_analysis_path"),)


class CodeDependency(Base):
    __tablename__ = "code_dependencies"
    id: Mapped[uuid.UUID] = _pk()
    analysis_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False)
    dep_id: Mapped[str] = mapped_column(String(80), nullable=False)
    file: Mapped[str] = mapped_column(String(1024), nullable=False)
    line: Mapped[int | None] = mapped_column(Integer)
    kind: Mapped[str | None] = mapped_column(String(32))
    table_name: Mapped[str | None] = mapped_column(String(200))
    column_name: Mapped[str | None] = mapped_column(String(200))
    function: Mapped[str | None] = mapped_column(String(400))
    confidence: Mapped[str | None] = mapped_column(String(16))
    snippet: Mapped[str | None] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(Json, default=dict)
    __table_args__ = (Index("ix_code_dependencies_lookup", "analysis_id", "table_name", "column_name"),)


class Finding(Base):
    __tablename__ = "findings"
    id: Mapped[uuid.UUID] = _pk()
    analysis_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False)
    finding_id: Mapped[str] = mapped_column(String(64), nullable=False)
    rule_id: Mapped[str] = mapped_column(String(16), nullable=False)
    rule_name: Mapped[str] = mapped_column(String(200), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    risk_category: Mapped[str] = mapped_column(String(64), nullable=False)
    schema_object: Mapped[str] = mapped_column(String(400), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    score: Mapped[int] = mapped_column(Integer, default=0)
    compatibility_status: Mapped[str] = mapped_column(String(16), nullable=False)
    verification_status: Mapped[str] = mapped_column(String(32), nullable=False)
    migration_file: Mapped[str | None] = mapped_column(String(255))
    statement_index: Mapped[int | None] = mapped_column(Integer)
    line: Mapped[int | None] = mapped_column(Integer)
    affected_files: Mapped[list] = mapped_column(Json, default=list)
    affected_functions: Mapped[list] = mapped_column(Json, default=list)
    source_locations: Mapped[list] = mapped_column(Json, default=list)
    detail: Mapped[dict] = mapped_column(Json, default=dict)  # full serialised finding (severity reason, score factors, affected code ...)
    created_at: Mapped[datetime] = _ts()
    evidence: Mapped[list[Evidence]] = relationship(back_populates="finding", cascade="all, delete-orphan")
    __table_args__ = (UniqueConstraint("analysis_id", "finding_id", name="uq_findings_analysis_finding"),
                      CheckConstraint("severity in ('CRITICAL','HIGH','MEDIUM','LOW','INFORMATIONAL','UNVERIFIED')", name="severity"),
                      Index("ix_findings_analysis_sev", "analysis_id", "severity"))


class Evidence(Base):
    __tablename__ = "evidence"
    id: Mapped[uuid.UUID] = _pk()
    finding_pk: Mapped[uuid.UUID] = mapped_column(ForeignKey("findings.id", ondelete="CASCADE"), nullable=False)
    analysis_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False)
    evidence_id: Mapped[str] = mapped_column(String(32), nullable=False)
    finding_id: Mapped[str] = mapped_column(String(64), nullable=False)
    type: Mapped[str] = mapped_column(String(24), nullable=False)
    reference: Mapped[str] = mapped_column(String(1024), nullable=False)
    line: Mapped[int | None] = mapped_column(Integer)
    statement: Mapped[str | None] = mapped_column(Text)
    schema_object: Mapped[str | None] = mapped_column(String(400))
    verification_result: Mapped[str] = mapped_column(String(16), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text)
    extra: Mapped[dict] = mapped_column(Json, default=dict)
    finding: Mapped[Finding] = relationship(back_populates="evidence")
    __table_args__ = (Index("ix_evidence_finding", "finding_pk"), Index("ix_evidence_analysis_type", "analysis_id", "type"))


class CompatibilityTest(Base):
    __tablename__ = "compatibility_tests"
    id: Mapped[uuid.UUID] = _pk()
    analysis_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    backend: Mapped[str | None] = mapped_column(String(16))
    server_version: Mapped[str | None] = mapped_column(String(64))
    data_provenance: Mapped[str | None] = mapped_column(String(16))
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    summary: Mapped[dict] = mapped_column(Json, default=dict)
    notes: Mapped[list] = mapped_column(Json, default=list)
    created_at: Mapped[datetime] = _ts()
    results: Mapped[list[TestResult]] = relationship(back_populates="test", cascade="all, delete-orphan", order_by="TestResult.seq")
    __table_args__ = (Index("ix_compat_tests_analysis", "analysis_id", "created_at"),)


class TestResult(Base):
    __test__ = False  # not a pytest class
    __tablename__ = "test_results"
    id: Mapped[uuid.UUID] = _pk()
    test_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("compatibility_tests.id", ondelete="CASCADE"), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)  # STATEMENT | QUERY | ORM | STRUCTURAL | CROSSCHECK
    reference: Mapped[str | None] = mapped_column(String(1024))  # file:line
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    sqlstate: Mapped[str | None] = mapped_column(String(8))
    message: Mapped[str | None] = mapped_column(Text)
    detail: Mapped[dict] = mapped_column(Json, default=dict)
    test: Mapped[CompatibilityTest] = relationship(back_populates="results")
    __table_args__ = (Index("ix_test_results_test", "test_id", "seq"),)


class Recommendation(Base):
    __tablename__ = "recommendations"
    id: Mapped[uuid.UUID] = _pk()
    analysis_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False)
    finding_pk: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("findings.id", ondelete="CASCADE"))
    finding_id: Mapped[str | None] = mapped_column(String(64))
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    steps: Mapped[list] = mapped_column(Json, default=list)
    safer_sql: Mapped[list] = mapped_column(Json, default=list)
    rollback_notes: Mapped[list] = mapped_column(Json, default=list)
    __table_args__ = (Index("ix_recommendations_analysis", "analysis_id"),)


class AgentEvent(Base):
    __tablename__ = "agent_events"
    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    analysis_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False)
    job_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    ts: Mapped[datetime] = _ts()
    event_type: Mapped[str] = mapped_column(String(16), nullable=False)  # NODE | TOOL | MODE | PLAN | ERROR | STATUS
    node: Mapped[str | None] = mapped_column(String(48))
    tool: Mapped[str | None] = mapped_column(String(80))
    status: Mapped[str | None] = mapped_column(String(16))
    summary: Mapped[str | None] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(Json, default=dict)
    __table_args__ = (Index("ix_agent_events_analysis_seq", "analysis_id", "seq"),)


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[uuid.UUID] = _pk()
    analysis_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)  # dependencies | compatibility | investigate
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="QUEUED")
    params: Mapped[dict] = mapped_column(Json, default=dict)
    result: Mapped[dict | None] = mapped_column(Json)
    error: Mapped[str | None] = mapped_column(Text)  # safe, user-facing message only
    created_at: Mapped[datetime] = _ts()
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    __table_args__ = (CheckConstraint("status in ('QUEUED','RUNNING','SUCCEEDED','FAILED','TIMED_OUT')", name="status"),
                      Index("ix_jobs_analysis", "analysis_id", "created_at"))


class AppSetting(Base):
    """Small key/value store for runtime settings changed by an administrator (e.g. the LLM switch). Never holds secrets."""
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(Json, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


