"""Static analysis pipeline: parse -> sequence check -> schema simulation -> code analysis -> risk engine.

Pure and deterministic; never executes migrations or application code and never talks to a database or an LLM.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from app.analysis.dependencies.models import RepoAnalysis
from app.analysis.dependencies.python_analyzer import analyze_repository
from app.analysis.dependencies.scanner import scan_repository
from app.analysis.parser.alembic_parser import parse_alembic_source
from app.analysis.parser.operations import ParsedMigration
from app.analysis.parser.sequence import SequenceReport, analyze_sequence, assign_implicit_parents
from app.analysis.parser.sql_parser import parse_sql_text
from app.analysis.schema.evolve import EvolutionResult, evolve
from app.analysis.schema.model import SchemaModel
from app.risk.context import RiskContext
from app.risk.engine import RiskEngine, RiskReport
from app.risk.pg_behavior import DEFAULT_PG_MAJOR


@dataclass
class MigrationInput:
    filename: str
    content: str
    kind: str | None = None  # "sql" | "alembic" | None (decide from extension / content)


@dataclass
class StaticResult:
    migrations: list[ParsedMigration]
    sequence: SequenceReport
    evolution: EvolutionResult
    repo: RepoAnalysis | None
    context: RiskContext
    report: RiskReport
    snapshot_changes: list = field(default_factory=list)


def parse_migrations(inputs: list[MigrationInput]) -> list[ParsedMigration]:
    out: list[ParsedMigration] = []
    idx = 0
    for m in inputs:
        kind = m.kind or ("alembic" if m.filename.endswith(".py") else "sql")
        pm = parse_alembic_source(m.content, m.filename, start_index=idx) if kind == "alembic" else \
            parse_sql_text(m.content, filename=m.filename, start_index=idx)
        idx += len(pm.statements)
        out.append(pm)
    return out


def run_static_analysis(baseline: SchemaModel, inputs: list[MigrationInput], *, repo_root: str | Path | None = None,
                        repo_exclude: list[str] | None = None, pg_major: int | None = None, data_facts: dict | None = None,
                        baseline_revision: str | None = None, options: dict | None = None, analysis_id: str | None = None,
                        repo: RepoAnalysis | None = None) -> StaticResult:
    migrations = parse_migrations(inputs)
    assign_implicit_parents(migrations)
    seq = analyze_sequence(migrations, baseline_revision)
    evo = evolve(baseline, migrations)
    if repo is None and repo_root is not None:
        repo = analyze_repository(scan_repository(repo_root, exclude_patterns=repo_exclude), baseline)
    ctx = RiskContext(changes=evo.changes, baseline=baseline, proposed=evo.proposed, migrations=migrations, issues=evo.issues, sequence=seq,
                      repo=repo, pg_major=pg_major or DEFAULT_PG_MAJOR, pg_version_known=pg_major is not None,
                      data_facts=data_facts or {}, data_available=bool(data_facts), options=options or {})
    report = RiskEngine().run(ctx, analysis_id)
    return StaticResult(migrations, seq, evo, repo, ctx, report)


@dataclass
class FullResult:
    static: StaticResult
    sandbox: object | None  # SandboxResult
    report: RiskReport


def run_with_sandbox(baseline_sql: str, inputs: list[MigrationInput], *, repo_root: str | Path | None = None, repo_exclude: list[str] | None = None,
                     synthetic_sql: str | None = None, sandbox_options=None, pg_major: int | None = None, analysis_id: str | None = None,
                     cluster=None) -> FullResult:
    """Static analysis -> sandbox execution (disposable PostgreSQL) -> risk engine re-run with measured facts -> merged report."""
    from app.analysis.schema.evolve import schema_from_sql
    from app.sandbox.merge import apply_sandbox_results
    from app.sandbox.runner import SandboxRunner

    baseline, _pm, _issues = schema_from_sql(baseline_sql, "baseline.sql")
    st = run_static_analysis(baseline, inputs, repo_root=repo_root, repo_exclude=repo_exclude, pg_major=pg_major, analysis_id=analysis_id)
    sb = SandboxRunner(sandbox_options, cluster=cluster).run(baseline_sql=baseline_sql, migrations=st.migrations, static_changes=st.evolution.changes,
                                                             static_proposed=st.evolution.proposed, repo=st.repo, synthetic_sql=synthetic_sql)
    report = st.report
    if sb.status != "UNAVAILABLE":
        ctx = st.context
        ctx.data_facts = dict(sb.data_facts)
        ctx.data_available = bool(sb.data_facts) and sb.data_provenance == "SYNTHETIC"
        ctx.options = {**ctx.options, "data_provenance": "SYNTHETIC" if sb.data_provenance == "SYNTHETIC" else "NONE"}
        if sb.server_major and not ctx.pg_version_known:
            ctx.pg_major, ctx.pg_version_known = sb.server_major, True
        if sb.data_provenance != "SYNTHETIC":
            # an empty sandbox database proves nothing about real data: row counts/NULL counts are only used when fixtures were loaded
            ctx.data_facts = {}
        report = RiskEngine().run(ctx, analysis_id)
        report = apply_sandbox_results(report, sb, ctx=ctx, analysis_id=analysis_id)
    return FullResult(st, sb, report)
