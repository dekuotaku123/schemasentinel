"""Analysis workflow service used by the API routes and the background jobs."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agents import AgentConfig, AgentRunner
from app.agents.state import AgentState, MigrationFile
from app.agents.tools import ToolEnv, ToolRegistry
from app.analysis.dependencies.python_analyzer import analyze_repository
from app.analysis.dependencies.scanner import scan_repository
from app.core.errors import ApiError, bad_request, conflict, not_found
from app.core.security import resolve_repo_path
from app.core.settings import Settings
from app.models import Analysis, Migration, Repository
from app.models.base import utcnow
from app.services import persistence as P
from app.services.ingest import IncomingFile, check_filename, git_diff_files, repo_files

MAX_SQL_TEXT = 5_000_000


@dataclass
class Ctx:
    settings: Settings
    agent_config: AgentConfig
    session_factory: object


def get_analysis(db: Session, analysis_id: uuid.UUID) -> Analysis:
    a = db.get(Analysis, analysis_id)
    if a is None:
        raise not_found("analysis")
    return a


# ------------------------------------------------------------------------------------------------------------ creation / input
def create_analysis(db: Session, ctx: Ctx, body) -> Analysis:
    repo_row = None
    if body.repository_path:
        p = resolve_repo_path(body.repository_path, ctx.settings.repo_roots)
        repo_row = db.scalar(select(Repository).where(Repository.path == str(p)))
        if repo_row is None:
            repo_row = Repository(path=str(p), name=p.name, exclude_patterns=list(body.exclude_patterns))
            db.add(repo_row)
            db.flush()
        elif body.exclude_patterns:
            repo_row.exclude_patterns = list(body.exclude_patterns)
    a = Analysis(name=body.name, repository_id=repo_row.id if repo_row else None, pg_major=body.pg_major, baseline_revision=body.baseline_revision,
                 options={"mode": body.mode, "max_rounds": body.max_rounds, "max_operations": body.max_operations})
    db.add(a)
    db.flush()
    if body.baseline_sql is not None:
        set_baseline(db, ctx, a, body.baseline_sql)
    if body.synthetic_sql is not None:
        set_synthetic(db, ctx, a, body.synthetic_sql)
    if body.migrations:
        add_migrations(db, ctx, a, [IncomingFile(check_filename(m.filename), m.content, "inline") for m in body.migrations])
    db.commit()
    return a


def _sql_text(text: str, what: str) -> str:
    if len(text.encode("utf-8", "ignore")) > MAX_SQL_TEXT:
        raise ApiError(413, "too_large", f"{what} exceeds {MAX_SQL_TEXT} bytes")
    if "\x00" in text:
        raise bad_request(f"{what} contains NUL bytes")
    return text


def set_baseline(db: Session, ctx: Ctx, a: Analysis, sql: str) -> None:
    P.save_schema(db, a, "BASELINE", None, sql_text=_sql_text(sql, "baseline schema"), source="STATIC_SQL")
    _invalidate(db, a, static=True, deps=True)


def set_synthetic(db: Session, ctx: Ctx, a: Analysis, sql: str) -> None:
    P.save_schema(db, a, "SYNTHETIC_DATA", None, sql_text=_sql_text(sql, "synthetic data"), source="SYNTHETIC")
    _invalidate(db, a, static=False)


def _invalidate(db: Session, a: Analysis, *, static: bool = True, deps: bool = False) -> None:
    """Inputs changed: derived results are stale.  They are removed, never silently reused."""
    from sqlalchemy import delete

    from app.models import CodeDependency, CodeFile, Finding, MigrationStatement, Recommendation

    db.execute(delete(Recommendation).where(Recommendation.analysis_id == a.id))
    db.execute(delete(Finding).where(Finding.analysis_id == a.id))
    a.report, a.report_source, a.overall_severity, a.overall_score = None, None, None, None
    if static:
        db.execute(delete(MigrationStatement).where(MigrationStatement.analysis_id == a.id))
        a.static_state = None
        a.status = "CREATED"
    if deps:
        db.execute(delete(CodeDependency).where(CodeDependency.analysis_id == a.id))
        db.execute(delete(CodeFile).where(CodeFile.analysis_id == a.id))
        a.dependency_graph = None
        a.status = "CREATED"


def add_migrations(db: Session, ctx: Ctx, a: Analysis, files: list[IncomingFile]) -> list[Migration]:
    if not files:
        raise bad_request("no migration files supplied", "no_files")
    if len(files) > ctx.settings.max_request_files:
        raise bad_request(f"too many files (max {ctx.settings.max_request_files})", "too_many_files")
    existing = {m.filename for m in a.migrations}
    nxt = (db.scalar(select(func.max(Migration.ordinal)).where(Migration.analysis_id == a.id)) or 0) + 1
    seen: set[str] = set()
    rows = []
    for f in files:
        if len(f.content.encode("utf-8", "ignore")) > ctx.settings.max_upload_bytes:
            raise ApiError(413, "file_too_large", f"{f.filename[:80]!r} exceeds {ctx.settings.max_upload_bytes} bytes")
        if f.filename in existing or f.filename in seen:
            raise conflict(f"migration file {f.filename!r} is already part of this analysis", "duplicate_migration")
        seen.add(f.filename)
        rows.append(Migration(analysis_id=a.id, ordinal=nxt, filename=f.filename, source=f.source, content=f.content, sha256=P.sha256(f.content)))
        nxt += 1
    db.add_all(rows)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise conflict("migration order conflict; retry", "order_conflict") from None
    db.refresh(a, ["migrations"])
    _invalidate(db, a, static=True)
    return rows


def ingest_repository_files(db: Session, ctx: Ctx, a: Analysis, rel_paths: list[str]) -> list[Migration]:
    root = _repo_root(db, ctx, a)
    return add_migrations(db, ctx, a, repo_files(root, rel_paths, ctx.settings.max_upload_bytes))


def ingest_git_diff(db: Session, ctx: Ctx, a: Analysis, base: str, head: str) -> list[Migration]:
    root = _repo_root(db, ctx, a)
    files = git_diff_files(root, base, head, ctx.settings.git_timeout_seconds, ctx.settings.max_upload_bytes, ctx.settings.max_request_files)
    if not files:
        raise bad_request("the git diff contains no added or modified migration files (.sql, or .py under a migrations/versions directory)", "no_migrations_in_diff")
    return add_migrations(db, ctx, a, files)


def _repo_root(db: Session, ctx: Ctx, a: Analysis) -> Path:
    if a.repository_id is None:
        raise bad_request("this analysis has no repository; set repository_path when creating it", "no_repository")
    repo = db.get(Repository, a.repository_id)
    return resolve_repo_path(repo.path, ctx.settings.repo_roots)


# ------------------------------------------------------------------------------------------------------------ state building
def build_state(db: Session, a: Analysis, *, with_deps: bool = True, synthetic: bool = True) -> AgentState:
    migs = db.scalars(select(Migration).where(Migration.analysis_id == a.id).order_by(Migration.ordinal)).all()
    if not migs:
        raise bad_request("the analysis has no migration files yet", "no_migrations")
    base = P.get_schema_row(db, a, "BASELINE")
    syn = P.get_schema_row(db, a, "SYNTHETIC_DATA") if synthetic else None
    repo = db.get(Repository, a.repository_id) if a.repository_id else None
    opts = a.options or {}
    st = AgentState(analysis_id=str(a.id), repository_path=repo.path if repo else None, repo_exclude=list(repo.exclude_patterns) if repo else [],
                    migration_files=[MigrationFile(filename=m.filename, content=m.content) for m in migs],
                    baseline_sql=base.sql_text if base else None, synthetic_sql=syn.sql_text if syn else None, pg_major=a.pg_major,
                    baseline_revision=a.baseline_revision, mode="deterministic", execution_status="RUNNING",
                    max_rounds=opts.get("max_rounds") or 3, max_ops=opts.get("max_operations") or 15)
    if with_deps:
        st.application_dependencies = P.load_repo(a)
    return st


def _registry(ctx: Ctx, cluster=None, sandbox_options=None) -> ToolRegistry:
    return ToolRegistry(ToolEnv(config=ctx.agent_config, cluster=cluster, sandbox_options=sandbox_options))


def _run(reg: ToolRegistry, st: AgentState, tool: str) -> None:
    t = reg.execute(st, tool, {}, requested_by="system")
    if t.status == "ERROR":
        raise ApiError(500, "analysis_failed", f"internal step '{tool}' failed")


def _finalize(ctx: Ctx, st: AgentState) -> None:
    """Evidence validation + deterministic report for the non-agent flows (same code as the agent's last two nodes)."""
    runner = AgentRunner(ctx.agent_config)
    st.execution_status = "RUNNING"
    runner.n_evidence(st)
    runner.n_report(st)


def _store_result(db: Session, a: Analysis, st: AgentState, source: str, status: str) -> None:
    P.save_findings(db, a, st)
    rep = st.risk_report
    a.overall_severity = rep.overall_severity.value if rep else None
    a.overall_score = rep.overall_score if rep else None
    a.report, a.report_source = P.jsonable(st.final_report), source
    a.status, a.error, a.updated_at = status, None, utcnow()


# ------------------------------------------------------------------------------------------------------------ stages
def _persist_static(db: Session, a: Analysis, st: AgentState) -> None:
    """Parsed statements, baseline / simulated schema and the static change list of a (completed) analysis state."""
    P.save_parsed(db, a, list(a.migrations), st.parsed_statements)
    base = P.get_schema_row(db, a, "BASELINE")
    P.save_schema(db, a, "BASELINE", st.baseline_schema, sql_text=base.sql_text if base else None, source="STATIC_SQL")
    P.save_schema(db, a, "PROPOSED", st.proposed_schema, source="STATIC_SIMULATION")
    evo = st.evolution
    a.static_state = P.jsonable({"changes": [c.model_dump(mode="json") for c in st.schema_changes],
                                 "issues": [i.model_dump(mode="json") for i in evo.issues] if evo else [],
                                 "sequence": st.migration_sequence.model_dump(mode="json") if st.migration_sequence else None,
                                 "notes": st.notes})


def stage_parse(db: Session, ctx: Ctx, a: Analysis) -> dict:
    st = build_state(db, a, with_deps=False)
    reg = _registry(ctx)
    _run(reg, st, "parse_migration")
    _run(reg, st, "inspect_baseline_schema")
    _run(reg, st, "compare_schemas")
    _persist_static(db, a, st)
    a.status = "PARSED" if a.status in ("CREATED", "FAILED") else a.status
    a.updated_at = utcnow()
    db.commit()
    statements = sum(len(m.statements) for m in st.parsed_statements)
    return {"migrations": len(st.parsed_statements), "statements": statements, "schema_changes": len(st.schema_changes),
            "simulation_issues": len(st.evolution.issues) if st.evolution else 0, "sequence_ok": st.migration_sequence.ok if st.migration_sequence else None,
            "parse_errors": sum(len(m.errors) for m in st.parsed_statements), "notes": st.notes}


def stage_dependencies(db: Session, ctx: Ctx, a: Analysis) -> dict:
    if a.repository_id is None:
        raise bad_request("this analysis has no repository; set repository_path when creating it", "no_repository")
    repo = db.get(Repository, a.repository_id)
    root = resolve_repo_path(repo.path, ctx.settings.repo_roots)
    base = P.get_schema_row(db, a, "BASELINE")
    if base is None or not base.sql_text:
        raise bad_request("a baseline schema is required before dependencies can be mapped to tables and columns", "no_baseline")
    from app.analysis.schema.evolve import schema_from_sql

    schema, _pm, _issues = schema_from_sql(base.sql_text, "baseline.sql")
    res = analyze_repository(scan_repository(root, exclude_patterns=list(repo.exclude_patterns) or None), schema)
    P.save_dependencies(db, a, res)
    repo.last_scanned_at = utcnow()
    repo.file_summary = P.jsonable(res.summary.model_dump(mode="json"))
    from sqlalchemy import delete

    from app.models import Finding, Recommendation

    db.execute(delete(Recommendation).where(Recommendation.analysis_id == a.id))
    db.execute(delete(Finding).where(Finding.analysis_id == a.id))  # findings were computed without these dependencies
    a.report = a.report_source = a.overall_severity = a.overall_score = None
    if a.status in ("CREATED", "PARSED", "ASSESSED", "TESTED", "INVESTIGATED"):
        a.status = "DEPENDENCIES_ANALYZED" if a.static_state is not None else a.status
    a.updated_at = utcnow()
    db.commit()
    return {"files_scanned": res.summary.files_scanned, "dependencies": len(res.dependencies), "models": len(res.models), "functions": len(res.functions),
            "unresolved": len(res.unresolved), "skipped": res.summary.files_skipped, "truncated": res.summary.truncated}


def stage_risk(db: Session, ctx: Ctx, a: Analysis) -> dict:
    st = build_state(db, a, with_deps=True, synthetic=False)
    reg = _registry(ctx)
    for t in ("parse_migration", "inspect_baseline_schema", "compare_schemas", "analyze_migration_risk", "generate_migration_recommendation"):
        _run(reg, st, t)
    if a.repository_id and st.application_dependencies is None:
        st.notes.append("No dependency analysis has been run: application impact is NOT assessed (run POST /dependencies first).")
    _finalize(ctx, st)
    _store_result(db, a, st, "static", "ASSESSED")
    db.commit()
    return _summary(st)


def stage_compat(db: Session, ctx: Ctx, a: Analysis, *, cluster=None, sandbox_options=None) -> dict:
    st = build_state(db, a, with_deps=True, synthetic=True)
    reg = _registry(ctx, cluster, sandbox_options)
    for t in ("parse_migration", "inspect_baseline_schema", "compare_schemas", "analyze_migration_risk"):
        _run(reg, st, t)
    reg.execute(st, "execute_isolated_migration_test", {}, requested_by="system")
    if st.compatibility_results is None:
        raise ApiError(409, "sandbox_not_run", st.tool_execution_history[-1].summary or "sandbox did not run")
    reg.execute(st, "analyze_migration_risk", {}, requested_by="system")
    st.risk_dirty = False
    reg.execute(st, "verify_application_compatibility", {}, requested_by="system")
    reg.execute(st, "generate_migration_recommendation", {}, requested_by="system")
    _finalize(ctx, st)
    test = P.save_compat_test(db, a, st.compatibility_results)
    _store_result(db, a, st, "compatibility", "TESTED")
    db.commit()
    return {**_summary(st), "test_id": str(test.id), "sandbox_status": st.compatibility_results.status}


def stage_investigate(db: Session, ctx: Ctx, a: Analysis, *, job_id: uuid.UUID | None, mode: str | None, cluster=None, sandbox_options=None) -> dict:
    st0 = build_state(db, a, with_deps=False, synthetic=True)
    writer = P.EventWriter(ctx.session_factory, a.id, job_id)
    cfg = ctx.agent_config
    runner = AgentRunner(cfg, persist=writer, cluster=cluster, sandbox_options=sandbox_options)
    opts = a.options or {}
    # the agent runs its own dependency analysis from the repository path, so results are consistent with the current files
    out = runner.run(migration_files=st0.migration_files, baseline_sql=st0.baseline_sql, repository_path=st0.repository_path, synthetic_sql=st0.synthetic_sql,
                     mode=mode or opts.get("mode") or cfg.agent_mode, analysis_id=str(a.id), pg_major=a.pg_major, baseline_revision=a.baseline_revision,
                     repo_exclude=st0.repo_exclude, max_rounds=opts.get("max_rounds"), max_ops=opts.get("max_operations"))
    a.mode = out.mode
    if out.execution_status in ("REJECTED_INPUT", "LLM_UNAVAILABLE", "FAILED") and out.risk_report is None:
        a.status, a.error = "FAILED", "; ".join(out.errors[:3])[:1000] or out.execution_status
        a.report, a.report_source = P.jsonable(out.final_report), "agent"
        a.updated_at = utcnow()
        db.commit()
        return {"execution_status": out.execution_status, "mode": out.mode, "errors": out.errors[:3]}
    _persist_static(db, a, out)
    _store_result(db, a, out, "agent", "INVESTIGATED")
    if out.application_dependencies is not None:
        P.save_dependencies(db, a, out.application_dependencies)
    if out.compatibility_results is not None:
        P.save_compat_test(db, a, out.compatibility_results)
    db.commit()
    return {**_summary(out), "execution_status": out.execution_status, "mode": out.mode,
            "rounds": out.round, "operations": out.ops_used, "stop_reason": out.stop_reason}


def _summary(st: AgentState) -> dict:
    rep = st.risk_report
    return {"overall_severity": rep.overall_severity.value if rep else None, "overall_score": rep.overall_score if rep else None,
            "findings": len(st.verified_findings) + len(st.unresolved_findings), "verified": len(st.verified_findings),
            "unresolved": len(st.unresolved_findings), "execution_status": st.execution_status}
