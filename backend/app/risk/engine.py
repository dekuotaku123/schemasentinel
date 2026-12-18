"""Risk engine: run every registered rule independently, validate evidence, score, de-duplicate and rank."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.risk.context import RiskContext
from app.risk.evidence import EvidenceValidator
from app.risk.models import Finding, Severity
from app.risk.rules.base import Rule
from app.risk.rules.columns import AddedRequiredColumn, ChangedColumnType, SetNotNull
from app.risk.rules.constraints import ConstraintChanges, ForeignKeyModifications
from app.risk.rules.enums import EnumModifications
from app.risk.rules.integrity import (
    MigrationSequenceIntegrity,
    StaticSimulationIssues,
    UnresolvedApplicationDependencies,
    UnsupportedOrUnresolvedSql,
)
from app.risk.rules.physical import IndexOperations, TableRewritesAndExpensiveOps
from app.risk.rules.removal import (
    DestructiveOperations,
    DroppedColumnUsedByCode,
    DroppedTableWithDependencies,
    RenamedColumn,
)
from app.risk.scoring import overall_score, overall_severity, score_finding

REQUIRED_RULE_IDS = [f"SS-R{n:03d}" for n in range(1, 13)]


def default_rules() -> list[Rule]:
    return [DroppedColumnUsedByCode(), DroppedTableWithDependencies(), RenamedColumn(), ChangedColumnType(), SetNotNull(), AddedRequiredColumn(),
            ConstraintChanges(), IndexOperations(), TableRewritesAndExpensiveOps(), DestructiveOperations(), ForeignKeyModifications(),
            EnumModifications(), MigrationSequenceIntegrity(), UnsupportedOrUnresolvedSql(), UnresolvedApplicationDependencies(),
            StaticSimulationIssues()]


@dataclass
class RiskReport:
    findings: list[Finding] = field(default_factory=list)
    discarded: list[dict] = field(default_factory=list)
    rule_errors: list[dict] = field(default_factory=list)  # a crashing rule never hides other findings, and is reported
    overall_severity: Severity = Severity.INFORMATIONAL
    overall_score: int = 0
    rules_run: list[str] = field(default_factory=list)

    def by_severity(self) -> dict[str, int]:
        out: dict[str, int] = {s.value: 0 for s in Severity}
        for f in self.findings:
            out[f.severity.value] += 1
        return out


class RiskEngine:
    def __init__(self, rules: list[Rule] | None = None):
        self.rules = rules if rules is not None else default_rules()

    def run(self, ctx: RiskContext, analysis_id: str | None = None) -> RiskReport:
        rep = RiskReport()
        found: list[Finding] = []
        for r in self.rules:
            rep.rules_run.append(r.rule_id)
            try:
                found.extend(r.evaluate(ctx))
            except Exception as ex:  # noqa: BLE001 - isolate rule failures, but never hide them
                rep.rule_errors.append({"rule_id": r.rule_id, "error": f"{type(ex).__name__}: {str(ex)[:200]}"})
                found.append(_rule_failure_finding(r, ex))
        kept, rep.discarded = EvidenceValidator(ctx).validate(found)
        seen: dict[str, Finding] = {}
        for f in kept:
            f.analysis_id = analysis_id
            seen.setdefault(f.finding_id, f)
        rep.findings = sorted((score_finding(f) for f in seen.values()),
                              key=lambda f: (-f.severity.rank, -f.score, f.rule_id, f.migration_file or "", f.statement_index or 0))
        rep.overall_severity = overall_severity(rep.findings)
        rep.overall_score = overall_score(rep.findings)
        return rep


def _rule_failure_finding(rule: Rule, ex: Exception) -> Finding:
    from app.risk.models import Evidence
    return Finding(rule_id=rule.rule_id, rule_name=rule.name, severity=Severity.UNVERIFIED, risk_category="ANALYSIS_LIMITATION",
                   schema_object="risk engine", description=f"Rule {rule.rule_id} failed internally ({type(ex).__name__}); its checks were not applied.",
                   evidence=[Evidence(type="STATIC_ANALYSIS", reference=f"rule:{rule.rule_id}", detail=f"{type(ex).__name__}: {str(ex)[:200]}")],
                   verification_status="UNVERIFIED", unverified_conditions=["Rule crashed; results for this rule are missing."]).finalize()
