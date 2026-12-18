"""Mapping between analysis objects and database rows."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.agents.state import AgentState
from app.analysis.dependencies.models import RepoAnalysis
from app.analysis.schema.model import SchemaModel
from app.models import (
    AgentEvent,
    Analysis,
    CodeDependency,
    CodeFile,
    CompatibilityTest,
    Evidence,
    Finding,
    Migration,
    MigrationStatement,
    Recommendation,
    SchemaObject,
    SchemaSnapshot,
    TestResult,
)
from app.models.base import utcnow


def jsonable(obj: Any) -> Any:
    """Round-trip through JSON so the value is safe for a JSONB column (datetimes, enums, sets ...)."""
    return json.loads(json.dumps(obj, default=_default))


def _default(o: Any):
    if hasattr(o, "model_dump"):
        return o.model_dump(mode="json")
    if isinstance(o, set | frozenset | tuple):
        return sorted(o, key=str)
    if hasattr(o, "isoformat"):
        return o.isoformat()
    if hasattr(o, "value"):
        return o.value
    if hasattr(o, "__dict__"):
        return {k: v for k, v in o.__dict__.items() if not k.startswith("_")}
    return str(o)


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "ignore")).hexdigest()


# ------------------------------------------------------------------------------------------------------------ schemas
def schema_objects(model: SchemaModel) -> list[tuple[str, str, str | None, dict]]:
    out: list[tuple[str, str, str | None, dict]] = []
    for q, t in model.tables.items():
        out.append(("TABLE", q, None, {"columns": len(t.columns)}))
        for c in t.columns:
            out.append(("COLUMN", f"{q}.{c.name}", q, c.model_dump(mode="json")))
        for k in t.constraints:
            out.append(("CONSTRAINT", f"{q}.{k.name or '<unnamed>'}", q, k.model_dump(mode="json")))
        for i in t.indexes:
            out.append(("INDEX", f"{q}.{i.name}", q, i.model_dump(mode="json")))
    for q, e in model.enums.items():
        out.append(("ENUM", q, None, e.model_dump(mode="json")))
    for q, v in model.views.items():
        out.append(("VIEW", q, None, v.model_dump(mode="json")))
    for q, s in model.sequences.items():
        out.append(("SEQUENCE", q, None, s.model_dump(mode="json")))
    return out


def save_schema(db: Session, a: Analysis, kind: str, model: SchemaModel | None, *, sql_text: str | None = None, source: str | None = None) -> SchemaSnapshot:
    old = db.scalar(select(SchemaSnapshot).where(SchemaSnapshot.analysis_id == a.id, SchemaSnapshot.kind == kind))
    if old is not None:
        db.delete(old)
        db.flush()
    row = SchemaSnapshot(analysis_id=a.id, kind=kind, source=source or (model.source if model else None), sql_text=sql_text,
                         model=jsonable(model.model_dump(mode="json")) if model is not None else None)
    db.add(row)
    db.flush()
    if model is not None:
        for typ, q, parent, d in schema_objects(model):
            db.add(SchemaObject(schema_id=row.id, analysis_id=a.id, object_type=typ, qname=q[:400], parent_qname=parent, definition=jsonable(d)))
    return row


def get_schema_row(db: Session, a: Analysis, kind: str) -> SchemaSnapshot | None:
    return db.scalar(select(SchemaSnapshot).where(SchemaSnapshot.analysis_id == a.id, SchemaSnapshot.kind == kind))


# ------------------------------------------------------------------------------------------------------------ migrations
def save_parsed(db: Session, a: Analysis, migrations: list[Migration], parsed: list) -> None:
    by_name = {m.filename: m for m in migrations}
    db.execute(delete(MigrationStatement).where(MigrationStatement.analysis_id == a.id))
    for pm in parsed:
        row = by_name[pm.filename]
        row.identifier, row.parent_identifier, row.kind, row.sha256 = pm.identifier, pm.parent_identifier, pm.kind, pm.sha256 or sha256(row.content)
        row.statement_count = len(pm.statements)
        tables = sorted({t for s in pm.statements for t in s.tables})
        row.affected_tables = tables
        row.errors = list(pm.errors)
        row.unsupported = [{"line": s.line_start, "reason": s.unsupported_reason or s.error or s.support} for s in pm.statements
                           if s.support in ("UNSUPPORTED", "PARSE_ERROR")] + [{"reason": u} for u in pm.unresolved_operations]
        for s in pm.statements:
            db.add(MigrationStatement(migration_id=row.id, analysis_id=a.id, idx=s.index, line_start=s.line_start, line_end=s.line_end,
                                      operation=s.kind, parse_status=s.support, sql=s.sql[:20000],
                                      objects=jsonable({"tables": s.tables, "columns": s.columns, "operations": [o.op.value for o in s.operations],
                                                        "error": s.error, "unresolved": s.unresolved})))


# ------------------------------------------------------------------------------------------------------------ dependencies
def save_dependencies(db: Session, a: Analysis, repo: RepoAnalysis) -> None:
    db.execute(delete(CodeDependency).where(CodeDependency.analysis_id == a.id))
    db.execute(delete(CodeFile).where(CodeFile.analysis_id == a.id))
    for f in repo.code_files:
        db.add(CodeFile(analysis_id=a.id, path=str(f.get("path"))[:1024], sha256=f.get("sha256"), size=f.get("size"), parse_status=f.get("parse_status")))
    for d in repo.dependencies:
        db.add(CodeDependency(analysis_id=a.id, dep_id=d.dep_id, file=d.file[:1024], line=d.line, kind=str(getattr(d.operation, "value", d.operation)),
                              table_name=d.table, column_name=",".join(d.columns)[:200] if d.columns else None, function=(d.function or "")[:400] or None,
                              confidence=str(getattr(d.confidence, "value", d.confidence)), snippet=(d.snippet or "")[:4000],
                              data=jsonable({"query_source": d.query_source, "resolution": d.resolution, "star": d.star, "model_class": d.model_class,
                                             "notes": d.notes, "function_id": d.function_id})))
    a.dependency_graph = jsonable(repo.model_dump(mode="json"))


def load_repo(a: Analysis) -> RepoAnalysis | None:
    return RepoAnalysis.model_validate(a.dependency_graph) if a.dependency_graph else None


# ------------------------------------------------------------------------------------------------------------ findings
def save_findings(db: Session, a: Analysis, state: AgentState) -> None:
    db.execute(delete(Recommendation).where(Recommendation.analysis_id == a.id))
    db.execute(delete(Finding).where(Finding.analysis_id == a.id))
    db.flush()
    verified = {f.finding_id for f in state.verified_findings}
    for f in state.verified_findings + state.unresolved_findings:
        d = jsonable(f.model_dump(mode="json"))
        d["verified"] = f.finding_id in verified
        row = Finding(analysis_id=a.id, finding_id=f.finding_id, rule_id=f.rule_id, rule_name=f.rule_name, severity=f.severity.value,
                      risk_category=f.risk_category, schema_object=f.schema_object[:400], description=f.description, score=f.score,
                      compatibility_status=f.compatibility_status, verification_status=f.verification_status, migration_file=f.migration_file,
                      statement_index=f.statement_index, line=f.line, affected_files=f.affected_files, affected_functions=f.affected_functions,
                      source_locations=f.source_locations, detail=d)
        db.add(row)
        db.flush()
        for e in f.evidence:
            db.add(Evidence(finding_pk=row.id, analysis_id=a.id, evidence_id=e.evidence_id, finding_id=f.finding_id, type=e.type,
                            reference=e.reference[:1024], line=e.line, statement=(e.statement or "")[:6000] or None, schema_object=(e.schema_object or "")[:400] or None,
                            verification_result=e.verification_result, detail=e.detail, extra=jsonable(e.extra)))
        if f.recommendation:
            r = f.recommendation
            db.add(Recommendation(analysis_id=a.id, finding_pk=row.id, finding_id=f.finding_id, summary=r.summary, steps=jsonable(r.steps),
                                  safer_sql=list(r.safer_sql), rollback_notes=list(r.rollback_notes)))


def finding_ids(db: Session, a: Analysis) -> list[str]:
    return list(db.scalars(select(Finding.finding_id).where(Finding.analysis_id == a.id)))


# ------------------------------------------------------------------------------------------------------------ compatibility tests
def save_compat_test(db: Session, a: Analysis, res: Any) -> CompatibilityTest:
    from datetime import datetime

    def ts(v: str | None):
        try:
            return datetime.fromisoformat(v) if v else None
        except ValueError:
            return None

    t = CompatibilityTest(analysis_id=a.id, status=res.status, backend=res.backend, server_version=res.server_version, data_provenance=res.data_provenance,
                          started_at=ts(res.started_at), finished_at=ts(res.finished_at), summary=jsonable(res.summary()), notes=list(res.notes))
    db.add(t)
    db.flush()
    seq = 0

    def add(kind: str, ref: str | None, status: str, sqlstate: str | None, message: str | None, detail: dict) -> None:
        nonlocal seq
        seq += 1
        db.add(TestResult(test_id=t.id, seq=seq, kind=kind, reference=ref, status=status, sqlstate=sqlstate, message=(message or "")[:4000] or None,
                          detail=jsonable(detail)))

    for s in res.statements:
        err = s.error or {}
        add("STATEMENT", f"{s.migration_file}:{s.line_start}", s.status, err.get("sqlstate"), err.get("message") or s.note,
            {"index": s.index, "sql": s.sql[:2000], "policy": s.policy, "duration_ms": s.duration_ms})
    for q in res.queries_introduced:
        add("QUERY", f"{q.file}:{q.line}", q.status, q.sqlstate, q.message, {"dep_id": q.dep_id, "function": q.function, "table": q.table,
                                                                             "note": "introduced by the migration (prepared before, fails after)"})
    for o in res.orm_introduced:
        add("ORM", f"{o.file}:{o.line}", o.code, None, o.detail, {"model": o.model, "table": o.table, "column": o.column})
    for i in res.structural_introduced:
        add("STRUCTURAL", f"{i['file']}:{i['line']}", i["code"], None, f"{i.get('table')}.{i.get('column') or ''}", i)
    for c in res.static_crosscheck:
        add("CROSSCHECK", None, "DIFFERENCE", None, str(c.get("detail") or c)[:500], c if isinstance(c, dict) else {"value": str(c)})
    if res.schema_before is not None:
        save_schema(db, a, "SANDBOX_BEFORE", res.schema_before, source="DATABASE")
    if res.schema_after is not None:
        save_schema(db, a, "SANDBOX_AFTER", res.schema_after, source="DATABASE")
    return t


# ------------------------------------------------------------------------------------------------------------ events
class EventWriter:
    """Writes agent events (new node visits, tool executions, mode events) for an analysis; used as the agent persistence callback."""

    def __init__(self, session_factory, analysis_id: uuid.UUID, job_id: uuid.UUID | None):
        self.sf, self.aid, self.job = session_factory, analysis_id, job_id
        self.nodes = self.tools = self.modes = self.plans = self.seq = 0

    def __call__(self, state: AgentState) -> None:
        rows: list[AgentEvent] = []

        def ev(kind: str, **kw):
            self.seq += 1
            rows.append(AgentEvent(analysis_id=self.aid, job_id=self.job, seq=self.seq, ts=utcnow(), event_type=kind, **kw))

        for n in state.node_trace[self.nodes:]:
            ev("NODE", node=n, status="OK", summary=f"node {n}")
        self.nodes = len(state.node_trace)
        for t in state.tool_execution_history[self.tools:]:
            ev("TOOL", tool=t.tool, status=t.status, summary=t.summary or t.error,
               data=jsonable({"requested_by": t.requested_by, "round": t.round, "counted": t.counted, "duration_ms": t.duration_ms, "error": t.error}))
        self.tools = len(state.tool_execution_history)
        for m in state.mode_events[self.modes:]:
            ev("MODE", status="INFO", summary=m[:1000])
        self.modes = len(state.mode_events)
        for p in state.planner_log[self.plans:]:
            ev("PLAN", status="INFO", summary=json.dumps(jsonable(p))[:1000], data=jsonable(p))
        self.plans = len(state.planner_log)
        if state.stop_reason and state.execution_status in ("FAILED", "REJECTED_INPUT", "LLM_UNAVAILABLE"):
            ev("ERROR", status=state.execution_status, summary=("; ".join(state.errors[:3]) or state.stop_reason)[:1000])
        if rows:
            with self.sf() as db:
                db.add_all(rows)
                db.commit()
