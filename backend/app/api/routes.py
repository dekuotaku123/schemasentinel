"""Versioned REST API (/api/v1)."""

from __future__ import annotations

import shutil
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app import __version__
from app.agents.llm import llm_status
from app.agents.report import render_markdown
from app.api.deps import Paging, analysis_dep, get_ctx, get_db
from app.core.errors import ApiError, bad_request, not_found
from app.core.llm_switch import switch
from app.core.security import resolve_repo_path
from app.models import (
    AgentEvent,
    Analysis,
    CodeDependency,
    CompatibilityTest,
    Finding,
    Job,
    Migration,
    MigrationStatement,
    Repository,
    TestResult,
)
from app.schemas.api import AnalysisCreate, AnalysisOut, InvestigateBody, JobOut, MigrationsAdd, Page, SqlBody
from app.services import analysis as svc
from app.services import persistence as P
from app.services.analysis import Ctx
from app.services.ingest import MIGRATION_DIR_HINTS, IncomingFile, check_filename, decode

router = APIRouter(prefix="/api/v1")
SEVERITIES = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFORMATIONAL", "UNVERIFIED"]


def _jobs(request: Request):
    return request.app.state.jobs


def job_out(request: Request, j: Job) -> JobOut:
    return JobOut(id=j.id, analysis_id=j.analysis_id, kind=j.kind, status=j.status, created_at=j.created_at, started_at=j.started_at,
                  finished_at=j.finished_at, overdue=_jobs(request).overdue(j), result=j.result, error=j.error)


def analysis_out(request: Request, db: Session, a: Analysis) -> AnalysisOut:
    repo = db.get(Repository, a.repository_id) if a.repository_id else None
    counts = dict(db.execute(select(Finding.severity, func.count()).where(Finding.analysis_id == a.id).group_by(Finding.severity)).all())
    n_mig = db.scalar(select(func.count()).select_from(Migration).where(Migration.analysis_id == a.id)) or 0
    n_dep = db.scalar(select(func.count()).select_from(CodeDependency).where(CodeDependency.analysis_id == a.id)) or 0
    n_test = db.scalar(select(func.count()).select_from(CompatibilityTest).where(CompatibilityTest.analysis_id == a.id)) or 0
    jobs = db.scalars(select(Job).where(Job.analysis_id == a.id).order_by(Job.created_at.desc()).limit(5)).all()
    return AnalysisOut(
        id=a.id, name=a.name, status=a.status, mode=a.mode, repository_path=repo.path if repo else None, pg_major=a.pg_major,
        overall_severity=a.overall_severity, overall_score=a.overall_score, report_source=a.report_source, error=a.error, created_at=a.created_at,
        updated_at=a.updated_at, migration_count=n_mig, finding_counts={k: counts.get(k, 0) for k in SEVERITIES if counts.get(k)},
        stages={"baseline": P.get_schema_row(db, a, "BASELINE") is not None, "parsed": a.static_state is not None, "dependencies": a.dependency_graph is not None,
                "assessed": a.report is not None, "compatibility_tested": n_test > 0, "has_dependencies_rows": n_dep > 0},
        jobs=[job_out(request, j) for j in jobs])


# ------------------------------------------------------------------------------------------------------------ health / model
@router.get("/health", tags=["health"])
def health() -> dict:
    return {"status": "ok", "service": "schemasentinel", "version": __version__, "time": datetime.now(UTC).isoformat(timespec="seconds")}


@router.get("/health/dependencies", tags=["health"])
def health_dependencies(request: Request, db: Session = Depends(get_db), ctx: Ctx = Depends(get_ctx)) -> dict:
    """Actual availability of every dependency.  Missing optional dependencies degrade features; they are reported, not hidden."""
    out: dict[str, Any] = {}
    try:
        db.execute(text("select 1"))
        rev = db.execute(text("select version_num from alembic_version")).scalar()
        out["database"] = {"status": "ok", "migration_revision": rev}
    except Exception:  # noqa: BLE001
        out["database"] = {"status": "unavailable", "detail": "the application database cannot be queried (is it migrated? run: python -m app.database.init)"}
    from app.sandbox.cluster import local_cluster_available
    from app.sandbox.docker_backend import docker_available

    ok, why = local_cluster_available()
    out["sandbox_local_postgres"] = {"status": "ok" if ok else "unavailable", "detail": "PostgreSQL server binaries found" if ok else why}
    dok, dwhy = docker_available()
    out["sandbox_docker"] = {"status": "ok" if dok else "unavailable", "detail": "docker daemon reachable" if dok else dwhy}
    out["git"] = {"status": "ok" if shutil.which("git") else "unavailable"}
    st = llm_status(ctx.agent_config)
    out["llm"] = {"status": st["status"], "detail": st["detail"], "model": st["model"]}
    out["repository_roots"] = [str(r) for r in request.app.state.settings.repo_roots]
    cfg = request.app.state.settings
    out["limits"] = {"max_upload_bytes": cfg.max_upload_bytes, "max_files_per_request": cfg.max_request_files, "max_page_size": cfg.max_page_size,
                     "job_timeout_seconds": cfg.job_timeout_seconds, "max_investigation_rounds": ctx.agent_config.max_investigation_rounds,
                     "max_diagnostic_operations": ctx.agent_config.max_diagnostic_operations, "sandbox_enabled": ctx.agent_config.allow_sandbox,
                     "sandbox_backend": ctx.agent_config.sandbox_backend, "supported_migration_files": [".sql", ".py (Alembic, parsed statically, never executed)"],
                     "repository_languages": ["python"]}
    out["configured_mode"] = ctx.agent_config.agent_mode
    out["overall"] = "ok" if out["database"]["status"] == "ok" else "degraded"
    return out


@router.get("/llm/status", tags=["llm"])
def get_llm_status(ctx: Ctx = Depends(get_ctx)) -> dict:
    """Actual local-model configuration and availability.  No secrets are involved or returned."""
    return {**llm_status(ctx.agent_config), "configuration": ctx.agent_config.public(), "switch": switch.state(),
            "modes": {"deterministic": "always available; no model is used",
                      "live": "requires Ollama, the configured model, and the administrator's LLM switch to be on"}}


# ------------------------------------------------------------------------------------------------------------ repositories
@router.get("/repositories/roots", tags=["repositories"])
def repository_roots(request: Request) -> dict:
    """Configured repository roots and the directories directly below them (for choosing a local repository)."""
    out = []
    for r in request.app.state.settings.repo_roots:
        subs = []
        if r.is_dir():
            subs = sorted(p.name for p in r.iterdir() if p.is_dir() and not p.name.startswith("."))[:200]
        out.append({"root": str(r), "exists": r.is_dir(), "subdirectories": subs})
    return {"roots": out}


@router.get("/repositories/migration-candidates", tags=["repositories"])
def migration_candidates(request: Request, path: str = Query(..., max_length=1024)) -> dict:
    """Lists candidate migration files (.sql, or .py below migrations/versions-like directories) of a repository."""
    root = resolve_repo_path(path, request.app.state.settings.repo_roots)
    skip = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".tox"}
    found: list[str] = []
    for p in sorted(root.rglob("*")):
        if len(found) >= 500:
            break
        rel = p.relative_to(root)
        if any(part in skip or part.startswith(".") for part in rel.parts) or not p.is_file() or p.is_symlink():
            continue
        suf = p.suffix.lower()
        if suf == ".sql" or (suf == ".py" and any(x.lower() in MIGRATION_DIR_HINTS for x in rel.parts[:-1]) and p.name not in ("__init__.py", "env.py")):
            found.append(rel.as_posix())
    return {"repository": str(root), "files": found, "truncated": len(found) >= 500}


# ------------------------------------------------------------------------------------------------------------ analyses
@router.post("/analyses", status_code=201, response_model=AnalysisOut, tags=["analyses"])
def create_analysis(body: AnalysisCreate, request: Request, db: Session = Depends(get_db), ctx: Ctx = Depends(get_ctx)):
    return analysis_out(request, db, svc.create_analysis(db, ctx, body))


@router.get("/analyses", response_model=Page, tags=["analyses"])
def list_analyses(request: Request, p: Paging = Depends(), status: str | None = Query(None, max_length=32), db: Session = Depends(get_db)):
    q = select(Analysis)
    if status:
        q = q.where(Analysis.status == status)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = db.scalars(q.order_by(Analysis.created_at.desc()).limit(p.limit).offset(p.offset)).all()
    return Page(items=[analysis_out(request, db, a).model_dump(mode="json") for a in rows], total=total, limit=p.limit, offset=p.offset)


@router.get("/analyses/{analysis_id}", response_model=AnalysisOut, tags=["analyses"])
def get_analysis(request: Request, a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db)):
    return analysis_out(request, db, a)


@router.delete("/analyses/{analysis_id}", status_code=204, tags=["analyses"])
def delete_analysis(a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db)):
    active = db.scalar(select(Job).where(Job.analysis_id == a.id, Job.status.in_(("QUEUED", "RUNNING"))))
    if active is not None:
        raise ApiError(409, "job_in_progress", "wait for the running job to finish before deleting the analysis")
    db.delete(a)
    db.commit()
    return Response(status_code=204)


# ------------------------------------------------------------------------------------------------------------ inputs
async def _read_upload(f, limit: int) -> bytes:
    data = await f.read(limit + 1)
    if len(data) > limit:
        raise ApiError(413, "file_too_large", f"{(f.filename or 'file')[:80]!r} exceeds the {limit} byte limit")
    return data


@router.post("/analyses/{analysis_id}/migrations", status_code=201, tags=["migrations"],
             openapi_extra={"requestBody": {"content": {
                 "application/json": {"schema": MigrationsAdd.model_json_schema()},
                 "multipart/form-data": {"schema": {"type": "object", "properties": {"files": {"type": "array", "items": {"type": "string", "format": "binary"}}}}}}}})
async def add_migrations(request: Request, a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db), ctx: Ctx = Depends(get_ctx)) -> dict:
    """Add migration files, in order: multipart upload (`files`), inline JSON (`files`), repository files (`repository_files`) or a git diff (`git_diff`)."""
    s = ctx.settings
    ctype = request.headers.get("content-type", "")
    if ctype.startswith("multipart/form-data"):
        form = await request.form(max_files=s.max_request_files, max_fields=20)
        incoming = []
        for f in form.getlist("files"):
            if not hasattr(f, "read"):
                raise bad_request("'files' must be file uploads", "invalid_form")
            name = check_filename(f.filename or "")
            incoming.append(IncomingFile(name, decode(await _read_upload(f, s.max_upload_bytes), name, s.max_upload_bytes), "upload"))
        rows = await run_in_threadpool(svc.add_migrations, db, ctx, a, incoming)
    else:
        try:
            body = MigrationsAdd.model_validate(await request.json())
        except ValueError:
            raise bad_request("request body must be valid JSON matching MigrationsAdd", "invalid_body") from None
        given = sum(bool(x) for x in (body.files, body.repository_files, body.git_diff))
        if given != 1:
            raise bad_request("provide exactly one of: files, repository_files, git_diff", "invalid_body")
        if body.files:
            rows = await run_in_threadpool(svc.add_migrations, db, ctx, a, [IncomingFile(check_filename(f.filename), f.content, "inline") for f in body.files])
        elif body.repository_files:
            rows = await run_in_threadpool(svc.ingest_repository_files, db, ctx, a, body.repository_files)
        else:
            rows = await run_in_threadpool(svc.ingest_git_diff, db, ctx, a, body.git_diff.base_ref, body.git_diff.head_ref)
    db.commit()
    return {"added": [{"id": str(m.id), "filename": m.filename, "ordinal": m.ordinal, "source": m.source, "sha256": m.sha256} for m in rows]}


async def _sql_from_request(request: Request, limit: int) -> str:
    ctype = request.headers.get("content-type", "")
    if ctype.startswith("multipart/form-data"):
        form = await request.form(max_files=1, max_fields=5)
        f = form.get("file")
        if f is None or not hasattr(f, "read"):
            raise bad_request("upload the SQL as form field 'file'", "invalid_form")
        return decode(await _read_upload(f, limit), f.filename or "file", limit)
    try:
        return SqlBody.model_validate(await request.json()).sql
    except ValueError:
        raise bad_request('send {"sql": "..."} or a multipart upload', "invalid_body") from None


@router.put("/analyses/{analysis_id}/baseline", tags=["migrations"])
async def put_baseline(request: Request, a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db), ctx: Ctx = Depends(get_ctx)) -> dict:
    """Set the baseline schema (schema-only SQL). Existing derived results are invalidated."""
    sql = await _sql_from_request(request, svc.MAX_SQL_TEXT)
    await run_in_threadpool(svc.set_baseline, db, ctx, a, sql)
    db.commit()
    return {"status": "ok", "bytes": len(sql.encode())}


@router.put("/analyses/{analysis_id}/synthetic-data", tags=["migrations"])
async def put_synthetic(request: Request, a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db), ctx: Ctx = Depends(get_ctx)) -> dict:
    """Optional synthetic fixture data for the sandbox. It is always labelled SYNTHETIC; it is never treated as production data."""
    sql = await _sql_from_request(request, svc.MAX_SQL_TEXT)
    await run_in_threadpool(svc.set_synthetic, db, ctx, a, sql)
    db.commit()
    return {"status": "ok", "provenance": "SYNTHETIC", "bytes": len(sql.encode())}


@router.get("/analyses/{analysis_id}/migrations", tags=["migrations"])
def list_migrations(a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db)) -> dict:
    rows = db.scalars(select(Migration).where(Migration.analysis_id == a.id).order_by(Migration.ordinal)).all()
    return {"items": [{"id": str(m.id), "ordinal": m.ordinal, "filename": m.filename, "kind": m.kind, "identifier": m.identifier,
                       "parent_identifier": m.parent_identifier, "source": m.source, "sha256": m.sha256, "statement_count": m.statement_count,
                       "affected_tables": m.affected_tables, "errors": m.errors, "unsupported": m.unsupported} for m in rows]}


@router.get("/analyses/{analysis_id}/migrations/{migration_id}", tags=["migrations"])
def get_migration(migration_id: uuid.UUID, a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db)) -> dict:
    m = db.get(Migration, migration_id)
    if m is None or m.analysis_id != a.id:
        raise not_found("migration")
    return {"id": str(m.id), "filename": m.filename, "ordinal": m.ordinal, "kind": m.kind, "identifier": m.identifier, "content": m.content,
            "statement_count": m.statement_count, "errors": m.errors, "unsupported": m.unsupported}


# ------------------------------------------------------------------------------------------------------------ parsing / schema
@router.post("/analyses/{analysis_id}/parse", tags=["parsing"])
def parse(a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db), ctx: Ctx = Depends(get_ctx)) -> dict:
    """Parse migrations statically (never executed), check their sequence and simulate the schema change."""
    return svc.stage_parse(db, ctx, a)


@router.get("/analyses/{analysis_id}/statements", response_model=Page, tags=["parsing"])
def statements(p: Paging = Depends(), migration: str | None = Query(None, max_length=255), support: str | None = Query(None, max_length=24),
               a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db)):
    q = select(MigrationStatement, Migration.filename).join(Migration, Migration.id == MigrationStatement.migration_id).where(MigrationStatement.analysis_id == a.id)
    if migration:
        q = q.where(Migration.filename == migration)
    if support:
        q = q.where(MigrationStatement.parse_status == support)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = db.execute(q.order_by(MigrationStatement.idx).limit(p.limit).offset(p.offset)).all()
    items = [{"index": s.idx, "migration_file": fn, "line_start": s.line_start, "line_end": s.line_end, "kind": s.operation, "support": s.parse_status,
              "sql": s.sql, **(s.objects or {})} for s, fn in rows]
    return Page(items=items, total=total, limit=p.limit, offset=p.offset)


@router.get("/analyses/{analysis_id}/schema", tags=["schema"])
def get_schema(which: str | None = Query(None, pattern="^(baseline|proposed|sandbox_before|sandbox_after)$"), a: Analysis = Depends(analysis_dep),
               db: Session = Depends(get_db)) -> dict:
    """Baseline and simulated (proposed) schema models; sandbox_before/after exist after a compatibility test."""
    kinds = [which.upper()] if which else ["BASELINE", "PROPOSED", "SANDBOX_BEFORE", "SANDBOX_AFTER"]
    out: dict[str, Any] = {}
    for k in kinds:
        row = P.get_schema_row(db, a, k)
        out[k.lower()] = {"source": row.source, "model": row.model} if row is not None and row.model is not None else None
    if all(v is None for v in out.values()):
        raise ApiError(409, "not_parsed", "no schema is available yet: set a baseline and call POST /parse")
    return out


@router.get("/analyses/{analysis_id}/schema/diff", tags=["schema"])
def schema_diff(change_type: str | None = Query(None, max_length=48), a: Analysis = Depends(analysis_dep)) -> dict:
    """Schema changes derived from the migration statements (exact) plus possible renames from the snapshot comparison (marked POSSIBLE)."""
    if a.static_state is None:
        raise ApiError(409, "not_parsed", "call POST /parse first")
    ch = a.static_state.get("changes", [])
    if change_type:
        ch = [c for c in ch if c.get("change_type") == change_type]
    return {"changes": ch, "simulation_issues": a.static_state.get("issues", []), "sequence": a.static_state.get("sequence"), "notes": a.static_state.get("notes", [])}


# ------------------------------------------------------------------------------------------------------------ dependencies
@router.post("/analyses/{analysis_id}/dependencies", status_code=202, response_model=JobOut, tags=["dependencies"])
def start_dependencies(request: Request, a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db), ctx: Ctx = Depends(get_ctx)):
    """Static (AST only) scan of the repository. Runs as a background job; nothing in the repository is imported or executed."""
    if a.repository_id is None:
        raise bad_request("this analysis has no repository", "no_repository")
    job = _jobs(request).submit(db, a, "dependencies", {}, lambda d, an, j: svc.stage_dependencies(d, ctx, an))
    return job_out(request, job)


@router.get("/analyses/{analysis_id}/dependencies", tags=["dependencies"])
def list_dependencies(p: Paging = Depends(), table: str | None = Query(None, max_length=200), column: str | None = Query(None, max_length=200),
                      confidence: str | None = Query(None, max_length=16), file: str | None = Query(None, max_length=500),
                      a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db)) -> dict:
    if a.dependency_graph is None:
        raise ApiError(409, "dependencies_not_analyzed", "call POST /dependencies first")
    q = select(CodeDependency).where(CodeDependency.analysis_id == a.id)
    if table:
        q = q.where(CodeDependency.table_name == table)
    if column:
        q = q.where(CodeDependency.column_name.contains(column))
    if confidence:
        q = q.where(CodeDependency.confidence == confidence)
    if file:
        q = q.where(CodeDependency.file == file)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = db.scalars(q.order_by(CodeDependency.file, CodeDependency.line).limit(p.limit).offset(p.offset)).all()
    items = [{"dep_id": d.dep_id, "file": d.file, "line": d.line, "kind": d.kind, "table": d.table_name, "columns": d.column_name, "function": d.function,
              "confidence": d.confidence, "snippet": d.snippet, **(d.data or {})} for d in rows]
    g = a.dependency_graph
    return {"items": items, "total": total, "limit": p.limit, "offset": p.offset, "summary": g.get("summary"),
            "models": [{"class": m.get("class_name") or m.get("name"), "table": m.get("table"), "file": m.get("file"), "line": m.get("line")} for m in g.get("models", [])][:300],
            "unresolved": sum(1 for d in g.get("dependencies", []) if d.get("confidence") == "UNRESOLVED" or d.get("resolution") == "UNRESOLVED"),
            "call_edges": len(g.get("call_edges", [])), "functions": len(g.get("functions", []))}


@router.get("/analyses/{analysis_id}/dependency-graph", tags=["dependencies"])
def dependency_graph(table: str | None = Query(None, max_length=200), a: Analysis = Depends(analysis_dep)) -> dict:
    """Layered graph: Database -> Table -> Column -> Application model -> Repository function -> Service function. Edges carry
    `confidence` (DIRECT = statically resolved, INFERRED = heuristic, UNRESOLVED)."""
    from app.analysis.dependencies.graph import build_layered_graph

    repo = P.load_repo(a)
    if repo is None:
        raise ApiError(409, "dependencies_not_analyzed", "call POST /dependencies first")
    return build_layered_graph(repo, table=table)


# ------------------------------------------------------------------------------------------------------------ risk
@router.post("/analyses/{analysis_id}/risk-assessment", tags=["risk"])
def risk_assessment(a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db), ctx: Ctx = Depends(get_ctx)) -> dict:
    """Static deterministic risk analysis (no sandbox execution). Persists findings, evidence and recommendations."""
    return svc.stage_risk(db, ctx, a)


@router.get("/analyses/{analysis_id}/findings", response_model=Page, tags=["risk"])
def list_findings(p: Paging = Depends(), severity: str | None = Query(None, pattern="^(CRITICAL|HIGH|MEDIUM|LOW|INFORMATIONAL|UNVERIFIED)$"),
                  rule_id: str | None = Query(None, max_length=16), verification_status: str | None = Query(None, max_length=32),
                  compatibility_status: str | None = Query(None, max_length=16), schema_object: str | None = Query(None, max_length=400),
                  a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db)):
    q = select(Finding).where(Finding.analysis_id == a.id)
    for col, val in ((Finding.severity, severity), (Finding.rule_id, rule_id), (Finding.verification_status, verification_status),
                     (Finding.compatibility_status, compatibility_status)):
        if val:
            q = q.where(col == val)
    if schema_object:
        q = q.where(Finding.schema_object.contains(schema_object))
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rank = func.array_position(SEVERITIES, Finding.severity)
    rows = db.scalars(q.order_by(rank, Finding.score.desc(), Finding.rule_id).limit(p.limit).offset(p.offset)).all()
    return Page(items=[r.detail for r in rows], total=total, limit=p.limit, offset=p.offset)


@router.get("/analyses/{analysis_id}/findings/{finding_id}", tags=["risk"])
def get_finding(finding_id: str, a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db)) -> dict:
    f = db.scalar(select(Finding).where(Finding.analysis_id == a.id, Finding.finding_id == finding_id))
    if f is None:
        raise not_found("finding")
    return f.detail


# ------------------------------------------------------------------------------------------------------------ compatibility tests
@router.post("/analyses/{analysis_id}/compatibility-tests", status_code=202, response_model=JobOut, tags=["compatibility"])
def start_compat(request: Request, a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db), ctx: Ctx = Depends(get_ctx)):
    """Run the migrations in a disposable PostgreSQL sandbox and test application SQL against the migrated schema (background job)."""
    if not ctx.agent_config.allow_sandbox:
        raise ApiError(409, "sandbox_disabled", "sandbox execution is disabled (SS_ALLOW_SANDBOX=0)")
    if P.get_schema_row(db, a, "BASELINE") is None or not P.get_schema_row(db, a, "BASELINE").sql_text:
        raise bad_request("a baseline schema is required", "no_baseline")
    cluster = getattr(request.app.state, "sandbox_cluster", None)
    job = _jobs(request).submit(db, a, "compatibility", {}, lambda d, an, j: svc.stage_compat(d, ctx, an, cluster=cluster))
    return job_out(request, job)


@router.get("/analyses/{analysis_id}/compatibility-tests", tags=["compatibility"])
def list_compat(a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db)) -> dict:
    rows = db.scalars(select(CompatibilityTest).where(CompatibilityTest.analysis_id == a.id).order_by(CompatibilityTest.created_at.desc())).all()
    return {"items": [{"id": str(t.id), "status": t.status, "backend": t.backend, "server_version": t.server_version, "data_provenance": t.data_provenance,
                       "started_at": t.started_at, "finished_at": t.finished_at, "summary": t.summary, "notes": t.notes} for t in rows]}


@router.get("/analyses/{analysis_id}/compatibility-tests/{test_id}", tags=["compatibility"])
def get_compat(test_id: uuid.UUID, p: Paging = Depends(), kind: str | None = Query(None, pattern="^(STATEMENT|QUERY|ORM|STRUCTURAL|CROSSCHECK)$"),
               a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db)) -> dict:
    t = db.get(CompatibilityTest, test_id)
    if t is None or t.analysis_id != a.id:
        raise not_found("compatibility test")
    q = select(TestResult).where(TestResult.test_id == t.id)
    if kind:
        q = q.where(TestResult.kind == kind)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = db.scalars(q.order_by(TestResult.seq).limit(p.limit).offset(p.offset)).all()
    return {"id": str(t.id), "status": t.status, "backend": t.backend, "server_version": t.server_version, "data_provenance": t.data_provenance,
            "started_at": t.started_at, "finished_at": t.finished_at, "summary": t.summary, "notes": t.notes,
            "results": {"items": [{"seq": r.seq, "kind": r.kind, "reference": r.reference, "status": r.status, "sqlstate": r.sqlstate, "message": r.message,
                                   "detail": r.detail} for r in rows], "total": total, "limit": p.limit, "offset": p.offset}}


# ------------------------------------------------------------------------------------------------------------ agent / jobs / events / report
@router.post("/analyses/{analysis_id}/investigate", status_code=202, response_model=JobOut, tags=["agent"])
def investigate(body: InvestigateBody, request: Request, a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db), ctx: Ctx = Depends(get_ctx)):
    """Run the agent (LangGraph) end to end. `mode` is `deterministic` or `live`; the mode is never switched silently."""
    mode = body.mode or (a.options or {}).get("mode") or ctx.agent_config.agent_mode
    if P.get_schema_row(db, a, "BASELINE") is None:
        raise bad_request("a baseline schema is required", "no_baseline")
    if not a.migrations:
        raise bad_request("add migration files first", "no_migrations")
    cluster = getattr(request.app.state, "sandbox_cluster", None)
    job = _jobs(request).submit(db, a, "investigate", {"mode": mode},
                                lambda d, an, j: svc.stage_investigate(d, ctx, an, job_id=j.id, mode=mode, cluster=cluster))
    return job_out(request, job)


@router.get("/analyses/{analysis_id}/events", tags=["agent"])
def events(after_seq: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=1000), event_type: str | None = Query(None, max_length=16),
           job_id: uuid.UUID | None = None, a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db)) -> dict:
    """Agent events in order (nodes, tool executions, plans, mode notes). Poll with `after_seq` to follow a running investigation."""
    q = select(AgentEvent).where(AgentEvent.analysis_id == a.id)
    if job_id:
        q = q.where(AgentEvent.job_id == job_id)
    if event_type:
        q = q.where(AgentEvent.event_type == event_type)
    rows = db.scalars(q.where(AgentEvent.seq > after_seq).order_by(AgentEvent.job_id, AgentEvent.seq).limit(limit)).all()
    items = [{"id": e.id, "job_id": str(e.job_id) if e.job_id else None, "seq": e.seq, "ts": e.ts, "type": e.event_type, "node": e.node, "tool": e.tool,
              "status": e.status, "summary": e.summary, "data": e.data} for e in rows]
    return {"items": items, "next_after_seq": max((i["seq"] for i in items), default=after_seq)}


@router.get("/analyses/{analysis_id}/jobs", tags=["jobs"])
def list_jobs(request: Request, a: Analysis = Depends(analysis_dep), db: Session = Depends(get_db)) -> dict:
    rows = db.scalars(select(Job).where(Job.analysis_id == a.id).order_by(Job.created_at.desc()).limit(50)).all()
    return {"items": [job_out(request, j).model_dump(mode="json") for j in rows]}


@router.get("/jobs/{job_id}", response_model=JobOut, tags=["jobs"])
def get_job(job_id: uuid.UUID, request: Request, db: Session = Depends(get_db)):
    j = db.get(Job, job_id)
    if j is None:
        raise not_found("job")
    return job_out(request, j)


@router.get("/analyses/{analysis_id}/report", tags=["reports"], response_model=None)
def report(format: str = Query("json", pattern="^(json|markdown)$"), a: Analysis = Depends(analysis_dep)):
    """The latest completed report. `report_source` says how it was produced (static | compatibility | agent); its `mode` block says whether a model was used."""
    if a.report is None:
        raise ApiError(404, "no_report", "no report yet: run risk-assessment, compatibility-tests or investigate")
    if format == "markdown":
        return PlainTextResponse(render_markdown(a.report), media_type="text/markdown; charset=utf-8")
    return {"report_source": a.report_source, "report": a.report}


