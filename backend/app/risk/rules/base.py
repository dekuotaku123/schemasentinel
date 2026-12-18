"""Rule base class and helpers shared by the individual rules."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.analysis.dependencies.models import CodeDependency
from app.analysis.schema.changes import ChangeType, SchemaChange
from app.risk.context import RiskContext, Usage
from app.risk.models import Evidence, Finding, Recommendation, Severity, VerificationStatus

LARGE_TABLE_ROWS = 1_000_000


class Rule(ABC):
    rule_id: str = ""
    name: str = ""
    category: str = ""
    description: str = ""
    severity_logic: str = ""  # human-readable documentation of the severity formula (surfaced in docs/RISK_ENGINE.md)

    @abstractmethod
    def evaluate(self, ctx: RiskContext) -> list[Finding]:
        ...

    # -- helpers ---------------------------------------------------------------------------
    def finding(self, ctx: RiskContext, change: SchemaChange | None, severity: Severity, schema_object: str, description: str, *,
                evidence: list[Evidence] | None = None, deps: list[CodeDependency] | None = None, recommendation: Recommendation | None = None,
                verification: VerificationStatus = "STATICALLY_DETERMINED", reason: str = "", unverified: list[str] | None = None,
                category: str | None = None) -> Finding:
        ev: list[Evidence] = []
        if change is not None:
            e = ctx.sql_evidence(change)
            if e:
                ev.append(e)
        ev.extend(evidence or [])
        f = Finding(rule_id=self.rule_id, rule_name=self.name, severity=severity, risk_category=category or self.category,
                    schema_object=schema_object, description=description, evidence=ev,
                    affected_code=ctx.affected_code(deps or []), recommendation=recommendation, verification_status=verification,
                    migration_file=change.migration_file if change else None, statement_index=change.statement_index if change else None,
                    line=change.line_start if change else None, severity_reason=reason, unverified_conditions=unverified or [])
        if deps:
            f.evidence.extend(ctx.code_evidence(deps, schema_object))
        return f.finalize()


def changes_of(ctx: RiskContext, *types: ChangeType) -> list[SchemaChange]:
    return [c for c in ctx.changes if c.change_type in types]


def table_created_before(ctx: RiskContext, change: SchemaChange) -> bool:
    """True when the table was created by an earlier statement of this analysis (so it holds no pre-existing rows)."""
    for c in ctx.changes:
        if c is change:
            return False
        if c.change_type == ChangeType.ADD_TABLE and c.table == change.table and c.schema_name == change.schema_name:
            return True
    return False


def table_rows(ctx: RiskContext, schema: str, table: str) -> int | None:
    v = ctx.fact(f"row_count:{schema}.{table}")
    return int(v) if v is not None else None


def escalate(sev: Severity) -> Severity:
    order = [Severity.LOW, Severity.MEDIUM, Severity.HIGH, Severity.CRITICAL]
    return order[min(order.index(sev) + 1, 3)] if sev in order else sev


def code_impact(ctx: RiskContext, u: Usage, *, broken_by_removal: bool = True) -> tuple[Severity, str, list[CodeDependency]]:
    """Shared severity formula for 'object removed/renamed while code references it'.

    * no static reference, mapping or unresolved possibility          -> LOW
    * >=1 reference, or the object is ORM-mapped (entity loads select it) -> HIGH
    * HIGH becomes CRITICAL when any of: a write (INSERT/UPDATE) names it, it is ORM-mapped and the table is
      loaded as a whole entity / ``SELECT *``, or it is referenced from >=3 distinct source files.
    * only table-wide ``SELECT *`` (no explicit use)                  -> MEDIUM
    """
    explicit = u.refs
    explicit_writes = [d for d in explicit if d.operation in ("INSERT", "UPDATE", "DELETE")]
    mapped = bool(u.model_defs)
    files = {d.file for d in explicit} | ({d.file for d in u.model_defs} if mapped else set())
    deps = list({d.dep_id: d for d in [*explicit, *u.model_defs]}.values())
    if not explicit and not mapped:
        if u.table_wide:
            return Severity.MEDIUM, "only table-wide reads (SELECT * / entity loads) reference the table; column use is implicit", list(u.table_wide)
        return Severity.LOW, "no static references or mappings found", []
    reasons = []
    sev = Severity.HIGH
    if explicit:
        reasons.append(f"{len(explicit)} explicit reference(s) in {len({d.file for d in explicit})} file(s)")
    if mapped:
        reasons.append("ORM/Core model maps the object (entity loads select it)")
    crit = []
    if explicit_writes:
        crit.append("a write path names it")
    if mapped and u.table_wide:
        crit.append("the table is also loaded as a whole entity / SELECT *")
    if len(files) >= 3:
        crit.append(f"referenced from {len(files)} distinct files")
    if crit:
        sev = Severity.CRITICAL
        reasons.append("escalated to CRITICAL because " + "; ".join(crit))
    return sev, "; ".join(reasons), deps
