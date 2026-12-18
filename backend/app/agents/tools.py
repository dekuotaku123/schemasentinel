"""The allowlisted, typed tool registry.

Every tool is a deterministic function over the agent state.  Tool arguments are closed Pydantic models (`extra="forbid"`) and
never contain paths, SQL or code: file locations and SQL come from the validated agent state, so neither the LLM nor text found
inside a migration / repository can redirect a tool.  Unknown tool names are rejected by `ToolRegistry.execute`.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from app.agents.config import AgentConfig
from app.agents.state import AgentState, ToolExecution, now_iso
from app.analysis.dependencies.python_analyzer import analyze_repository
from app.analysis.dependencies.scanner import scan_repository
from app.analysis.parser.sequence import analyze_sequence, assign_implicit_parents
from app.analysis.schema.evolve import evolve, schema_from_sql
from app.analysis.schema.model import SchemaModel
from app.pipeline import MigrationInput, parse_migrations
from app.risk.context import RiskContext
from app.risk.engine import RiskEngine
from app.risk.models import Severity
from app.risk.pg_behavior import DEFAULT_PG_MAJOR


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoArgs(_Args):
    pass


class ExecuteArgs(_Args):
    with_synthetic_data: bool = True  # only has an effect when the caller supplied synthetic fixture SQL


@dataclass
class ToolEnv:
    config: AgentConfig
    cluster: Any = None  # optional pre-started LocalCluster (tests)
    sandbox_options: Any = None


@dataclass
class ToolResult:
    summary: str
    ok: bool = True
    skipped: bool = False
    data: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args: type[BaseModel]
    fn: Callable[[AgentState, ToolEnv, Any], ToolResult]
    diagnostic: bool = True  # counts against the diagnostic-operation budget when requested by a planner
    runs_once: bool = True


# ------------------------------------------------------------------------------------------------------ tools
def _inputs(state: AgentState) -> list[MigrationInput]:
    return [MigrationInput(m.filename, m.content, m.kind) for m in state.migration_files]


def parse_migration(state: AgentState, env: ToolEnv, _a: NoArgs) -> ToolResult:
    """Parse migration files (SQL via SQLGlot, Alembic via AST) without executing anything."""
    state.parsed_statements = parse_migrations(_inputs(state))
    assign_implicit_parents(state.parsed_statements)
    state.migration_sequence = analyze_sequence(state.parsed_statements, state.baseline_revision)
    n = sum(len(m.statements) for m in state.parsed_statements)
    errs = sum(len(m.errors) for m in state.parsed_statements)
    return ToolResult(f"parsed {len(state.parsed_statements)} migration file(s), {n} statement(s), {errs} parse error(s)",
                      data={"files": len(state.parsed_statements), "statements": n, "parse_errors": errs})


def inspect_baseline_schema(state: AgentState, env: ToolEnv, _a: NoArgs) -> ToolResult:
    if state.baseline_schema is not None:
        return ToolResult(f"baseline schema already provided ({len(state.baseline_schema.tables)} tables)", skipped=True)
    if not state.baseline_sql:
        state.baseline_schema = SchemaModel(source="STATIC_SQL", notes=["no baseline schema supplied"])
        state.notes.append("No baseline schema was supplied: the analysis starts from an empty schema, so statements that reference "
                           "existing objects are reported as simulation issues and impacts on existing tables cannot be established.")
        return ToolResult("no baseline supplied; using an empty schema", skipped=True)
    schema, _pm, issues = schema_from_sql(state.baseline_sql, "baseline.sql")
    state.baseline_schema = schema
    if issues:
        state.notes.append(f"{len(issues)} issue(s) while reading the baseline schema SQL (first: {issues[0].message[:160]})")
    return ToolResult(f"baseline: {len(schema.tables)} tables, {len(schema.enums)} enums, {len(schema.views)} views",
                      data={"tables": len(schema.tables), "issues": len(issues)})


def analyze_application_dependencies(state: AgentState, env: ToolEnv, _a: NoArgs) -> ToolResult:
    if not state.repository_path:
        return ToolResult("no repository supplied; application impact cannot be assessed", skipped=True)
    if state.baseline_schema is None:
        return ToolResult("baseline schema required first", ok=False)
    scan = scan_repository(state.repository_path, exclude_patterns=state.repo_exclude or None)
    state.application_dependencies = analyze_repository(scan, state.baseline_schema)
    r = state.application_dependencies
    unresolved = len(r.unresolved)
    return ToolResult(f"{len(r.dependencies)} dependencies, {len(r.models)} models, {len(r.functions)} functions; {unresolved} unresolved",
                      data={"dependencies": len(r.dependencies), "unresolved": unresolved})


def compare_schemas(state: AgentState, env: ToolEnv, _a: NoArgs) -> ToolResult:
    if state.baseline_schema is None or not state.parsed_statements and not state.migration_files:
        return ToolResult("baseline and parsed migrations required first", ok=False)
    evo = evolve(state.baseline_schema, state.parsed_statements)
    state.schema_changes, state.proposed_schema = evo.changes, evo.proposed
    state.evolution = evo
    return ToolResult(f"{len(evo.changes)} schema change(s); {len(evo.issues)} simulation issue(s)",
                      data={"changes": len(evo.changes), "issues": len(evo.issues)})


def _build_context(state: AgentState) -> RiskContext:
    evo = state.evolution
    return RiskContext(changes=state.schema_changes, baseline=state.baseline_schema, proposed=state.proposed_schema or state.baseline_schema,
                       migrations=state.parsed_statements, issues=list(evo.issues) if evo else [], sequence=state.migration_sequence,
                       repo=state.application_dependencies, pg_major=state.pg_major or DEFAULT_PG_MAJOR, pg_version_known=state.pg_major is not None,
                       data_facts={}, data_available=False, options={})


def analyze_migration_risk(state: AgentState, env: ToolEnv, _a: NoArgs) -> ToolResult:
    if state.baseline_schema is None or state.proposed_schema is None:
        return ToolResult("compare_schemas must run first", ok=False)
    ctx = _build_context(state)
    sb = state.compatibility_results
    if sb is not None and sb.status != "UNAVAILABLE":
        ctx.data_facts = dict(sb.data_facts) if sb.data_provenance == "SYNTHETIC" else {}
        ctx.data_available = bool(ctx.data_facts)
        ctx.options = {"data_provenance": "SYNTHETIC" if sb.data_provenance == "SYNTHETIC" else "NONE"}
        if sb.server_major and not ctx.pg_version_known:
            ctx.pg_major, ctx.pg_version_known = sb.server_major, True
    state.risk_context = ctx
    state.risk_report = RiskEngine().run(ctx, state.analysis_id)
    state.compat_applied = False
    state.candidate_risks = list(state.risk_report.findings)
    rep = state.risk_report
    return ToolResult(f"{len(rep.findings)} candidate finding(s); overall {rep.overall_severity.value} (score {rep.overall_score})",
                      data={"findings": len(rep.findings), "overall": rep.overall_severity.value, "by_severity": rep.by_severity()})


def execute_isolated_migration_test(state: AgentState, env: ToolEnv, a: ExecuteArgs) -> ToolResult:
    if not env.config.allow_sandbox:
        return ToolResult("sandbox execution is disabled by configuration (SS_ALLOW_SANDBOX=0)", skipped=True)
    if not state.baseline_sql:
        return ToolResult("a baseline schema SQL file is required to build the sandbox database", skipped=True)
    from app.sandbox.runner import SandboxOptions, SandboxRunner

    opts = env.sandbox_options or SandboxOptions(backend=env.config.sandbox_backend)
    res = SandboxRunner(opts, cluster=env.cluster).run(
        baseline_sql=state.baseline_sql, migrations=state.parsed_statements, static_changes=state.schema_changes,
        static_proposed=state.proposed_schema, repo=state.application_dependencies,
        synthetic_sql=state.synthetic_sql if a.with_synthetic_data else None)
    state.compatibility_results = res
    state.risk_dirty = True
    s = res.summary()
    return ToolResult(f"sandbox {res.status}: {s['executed']} executed, {s['failed']} failed, {s['not_executed']} not executed",
                      ok=res.status in ("COMPLETED", "FAILED", "INCOMPLETE", "UNAVAILABLE"), data=s)


def verify_application_compatibility(state: AgentState, env: ToolEnv, _a: NoArgs) -> ToolResult:
    from app.sandbox.merge import apply_sandbox_results

    sb = state.compatibility_results
    if state.risk_report is None:
        return ToolResult("analyze_migration_risk must run first", ok=False)
    if sb is None:
        state.compat_summary = {"status": "NOT_TESTED", "reason": "the migration was not executed in the sandbox"}
        return ToolResult("no sandbox result available: compatibility NOT TESTED", skipped=True)
    if state.compat_applied:
        return ToolResult("sandbox results already merged into the report", skipped=True)
    state.risk_report = apply_sandbox_results(state.risk_report, sb, ctx=state.risk_context, analysis_id=state.analysis_id)
    state.compat_applied = True
    state.candidate_risks = list(state.risk_report.findings)
    inc = [f for f in state.risk_report.findings if f.compatibility_status == "INCOMPATIBLE"]
    state.compat_summary = {"status": sb.status, "incompatible_findings": [f.finding_id for f in inc],
                            "queries_introduced": len(sb.queries_introduced), "orm_introduced": len(sb.orm_introduced),
                            "structural_introduced": len(sb.structural_introduced), "crosscheck": sb.crosscheck_status}
    return ToolResult(f"sandbox results merged: {len(inc)} incompatible finding(s)", data=state.compat_summary)


def inspect_migration_history(state: AgentState, env: ToolEnv, _a: NoArgs) -> ToolResult:
    seq = state.migration_sequence
    if seq is None:
        return ToolResult("parse_migration must run first", ok=False)
    issues = [i.model_dump() if hasattr(i, "model_dump") else dict(i) for i in seq.issues]
    state.history_report = {"ok": seq.ok, "provided_order": seq.provided_order, "suggested_order": seq.suggested_order, "issues": issues,
                            "explicit_chain": [m.identifier for m in state.parsed_statements if m.metadata_explicit],
                            "note": "a suggested order is advisory only; the provided order is never changed"}
    return ToolResult(f"{len(seq.provided_order)} migration(s); {len(issues)} sequence issue(s)", data={"ok": seq.ok, "issues": len(issues)})


def generate_migration_recommendation(state: AgentState, env: ToolEnv, _a: NoArgs) -> ToolResult:
    if state.risk_report is None:
        return ToolResult("analyze_migration_risk must run first", ok=False)
    recs: list[dict] = []
    for f in state.risk_report.findings:
        if f.recommendation and f.severity.rank >= Severity.LOW.rank or (f.recommendation and f.severity == Severity.UNVERIFIED):
            recs.append({"finding_id": f.finding_id, "severity": f.severity.value, "schema_object": f.schema_object,
                         "summary": f.recommendation.summary, "steps": f.recommendation.steps, "safer_sql": f.recommendation.safer_sql,
                         "rollback_notes": f.recommendation.rollback_notes})
    state.recommendations = recs
    return ToolResult(f"{len(recs)} recommendation(s) assembled from deterministic findings", data={"count": len(recs)})


REGISTRY_SPECS: list[ToolSpec] = [
    ToolSpec("parse_migration", "Parse the supplied migration files (SQL and Alembic, statically) and check their sequence.", NoArgs, parse_migration,
             diagnostic=False),
    ToolSpec("inspect_baseline_schema", "Build the baseline schema model from the supplied schema SQL.", NoArgs, inspect_baseline_schema, diagnostic=False),
    ToolSpec("analyze_application_dependencies", "Statically scan the repository for SQL, ORM models and code that touches database objects.", NoArgs,
             analyze_application_dependencies, diagnostic=False),
    ToolSpec("compare_schemas", "Simulate the migrations on the baseline and list the schema changes.", NoArgs, compare_schemas, diagnostic=False),
    ToolSpec("analyze_migration_risk", "Run every deterministic risk rule and validate evidence.", NoArgs, analyze_migration_risk, diagnostic=False,
             runs_once=False),
    ToolSpec("execute_isolated_migration_test", "Run the migrations in a disposable PostgreSQL sandbox, validate application SQL against the migrated schema.",
             ExecuteArgs, execute_isolated_migration_test),
    ToolSpec("verify_application_compatibility", "Merge sandbox results (failed statements, broken queries, ORM mismatches) into the findings.", NoArgs,
             verify_application_compatibility),
    ToolSpec("inspect_migration_history", "Report on the migration chain: order, gaps, branches, duplicates.", NoArgs, inspect_migration_history),
    ToolSpec("generate_migration_recommendation", "Assemble expand-and-contract recommendations from the verified findings.", NoArgs,
             generate_migration_recommendation),
]

ALLOWED_TOOLS: tuple[str, ...] = tuple(t.name for t in REGISTRY_SPECS)
# tools a planner (deterministic or LLM) may request in the investigation loop; the pipeline tools above them are run by the graph itself
PLANNABLE_TOOLS: tuple[str, ...] = ("execute_isolated_migration_test", "verify_application_compatibility", "inspect_migration_history",
                                    "generate_migration_recommendation")


class ToolRegistry:
    def __init__(self, env: ToolEnv):
        self.env = env
        self.specs = {t.name: t for t in REGISTRY_SPECS}

    def describe(self, names: tuple[str, ...] = PLANNABLE_TOOLS) -> list[dict]:
        return [{"name": n, "description": self.specs[n].description} for n in names]

    def execute(self, state: AgentState, name: str, args: dict | None = None, *, requested_by: str = "system") -> ToolExecution:
        te = ToolExecution(seq=len(state.tool_execution_history) + 1, tool=str(name)[:80], args=dict(args or {}), requested_by=requested_by,  # type: ignore[arg-type]
                           round=state.round, started_at=now_iso())
        spec = self.specs.get(name)
        if spec is None:
            te.status, te.error = "REJECTED", "tool is not on the allowlist"
            state.tool_execution_history.append(te)
            return te
        counted = spec.diagnostic and requested_by != "system"
        if spec.runs_once and name in state.executed_tools():
            te.status, te.summary = "SKIPPED", "already executed in this analysis"
            state.tool_execution_history.append(te)
            return te
        if counted and state.ops_used >= state.max_ops:
            te.status, te.error = "REJECTED", f"diagnostic operation budget exhausted ({state.max_ops})"
            state.tool_execution_history.append(te)
            return te
        try:
            parsed = spec.args.model_validate(args or {})
        except ValidationError:
            te.status, te.error = "REJECTED", "invalid tool arguments"
            state.tool_execution_history.append(te)
            return te
        t0 = time.monotonic()
        try:
            res = spec.fn(state, self.env, parsed)
            te.status = "OK" if res.ok else "ERROR"
            if res.skipped:
                te.status = "SKIPPED"
            te.summary = res.summary[:300]
        except Exception as ex:  # noqa: BLE001 - tool failures are recorded, the run continues and reports the failure
            te.status, te.error = "ERROR", f"{type(ex).__name__}: {str(ex)[:200]}"
            state.errors.append(f"tool {name} failed: {type(ex).__name__}")
        te.duration_ms = round((time.monotonic() - t0) * 1000, 1)
        if counted:
            te.counted = True
            state.ops_used += 1
        state.tool_execution_history.append(te)
        return te
