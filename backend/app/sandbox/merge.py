"""Merge sandbox execution results into the risk report.

* execution failure         -> finding becomes INCOMPATIBLE with DATABASE_EXECUTION evidence (severity >= HIGH)
* introduced query/ORM/column breakages that map to a finding's affected code -> INCOMPATIBLE + COMPATIBILITY_TEST evidence
* breakages not covered by any rule, blocked statements, static-vs-catalog divergence -> additional findings
* a finding is only marked COMPATIBLE when its affected code was actually checked and passed.  COMPATIBLE never means "safe".
"""

from __future__ import annotations

from app.risk.engine import RiskReport
from app.risk.models import Evidence, Finding, Recommendation, Severity
from app.risk.scoring import overall_score, overall_severity, score_finding
from app.sandbox.runner import SandboxResult, StatementResult

DATA_SQLSTATE_CLASSES = ("22", "23")  # data exception / integrity constraint violation: depends on the loaded data


def _stmt_key(f: Finding) -> tuple[str | None, int | None]:
    return f.migration_file, f.statement_index


def _bump(f: Finding, minimum: Severity) -> None:
    if f.severity.rank < minimum.rank or f.severity == Severity.UNVERIFIED:
        f.severity = minimum


def apply_sandbox_results(report: RiskReport, res: SandboxResult, *, ctx=None, analysis_id: str | None = None) -> RiskReport:
    if res.status == "UNAVAILABLE":
        report.discarded.append({"reason": "sandbox unavailable", "detail": "; ".join(res.notes)})
        return report
    stmts: dict[tuple[str, int], StatementResult] = {(s.migration_file, s.index): s for s in res.statements}
    q_introduced = {q.dep_id: q for q in res.queries_introduced}
    s_introduced: dict[str, list[dict]] = {}
    for i in res.structural_introduced:
        s_introduced.setdefault(i["dep_id"], []).append(i)
    q_after = {q.dep_id: q for q in res.queries_after}
    covered_deps: set[str] = set()
    covered_stmts: set[tuple[str, int]] = set()
    synthetic = res.data_provenance == "SYNTHETIC"

    for f in report.findings:
        st = stmts.get((f.migration_file or "", f.statement_index if f.statement_index is not None else -1))
        if st is not None:
            covered_stmts.add((st.migration_file, st.index))
            if st.status == "FAILED" and st.error:
                e = st.error
                f.compatibility_status = "INCOMPATIBLE"
                data_dep = (e.get("sqlstate") or "")[:2] in DATA_SQLSTATE_CLASSES
                f.verification_status = "SYNTHETIC_DATA_VERIFIED" if (data_dep and synthetic) else "EXECUTION_VERIFIED"
                _bump(f, Severity.HIGH)
                f.evidence.append(Evidence(type="DATABASE_EXECUTION", reference=f"sandbox:{res.backend}", line=st.line_start, statement=st.sql[:400],
                                           schema_object=f.schema_object, verification_result="VERIFIED",
                                           detail=f"statement FAILED in the sandbox (SQLSTATE {e.get('sqlstate')}): {e.get('message')}"
                                                  + (" - depends on synthetic fixture data, not production data" if data_dep and synthetic else ""),
                                           extra={"sqlstate": e.get("sqlstate")}))
            elif st.status == "EXECUTED":
                f.evidence.append(Evidence(type="DATABASE_EXECUTION", reference=f"sandbox:{res.backend}", line=st.line_start, statement=st.sql[:400],
                                           schema_object=f.schema_object, verification_result="VERIFIED",
                                           detail=f"statement executed successfully in the sandbox ({st.duration_ms} ms); this does not establish application compatibility"))
            elif st.status in ("BLOCKED", "MANUAL_REVIEW", "SKIPPED_UNRESOLVED"):
                f.evidence.append(Evidence(type="COMPATIBILITY_TEST", reference=f"sandbox:{res.backend}", line=st.line_start, statement=st.sql[:400],
                                           schema_object=f.schema_object, verification_result="NOT_RUN", detail=st.note or st.status))
                f.unverified_conditions.append(f"statement was not executed in the sandbox: {st.note or st.status}")
        # code-level results
        dep_ids = {c.dependency_id for c in f.affected_code if c.dependency_id}
        hit_q = [q_introduced[d] for d in dep_ids if d in q_introduced]
        hit_s = [i for d in dep_ids for i in s_introduced.get(d, [])]
        for q in hit_q:
            f.evidence.append(Evidence(type="COMPATIBILITY_TEST", reference=q.file, line=q.line, schema_object=f.schema_object,
                                       statement=None, verification_result="VERIFIED",
                                       detail=f"application SQL no longer prepares against the migrated schema (SQLSTATE {q.sqlstate}): {q.message}",
                                       extra={"dep_id": q.dep_id}))
        for i in hit_s[:10]:
            f.evidence.append(Evidence(type="COMPATIBILITY_TEST", reference=i["file"], line=i["line"], schema_object=f.schema_object,
                                       verification_result="VERIFIED", detail=f"code references {i['table']}.{i['column'] or ''} which no longer exists "
                                       f"({i['code']})", extra={"dep_id": i["dep_id"]}))
        if hit_q or hit_s:
            f.compatibility_status = "INCOMPATIBLE"
            if f.verification_status in ("STATICALLY_DETERMINED", "INFERRED", "UNVERIFIED"):
                f.verification_status = "EXECUTION_VERIFIED"
            covered_deps.update(dep_ids)
        elif dep_ids and st is not None and st.status == "EXECUTED" and f.compatibility_status == "NOT_TESTED":
            checked = [q_after[d] for d in dep_ids if d in q_after and q_after[d].status != "SKIPPED"]
            if checked and all(q.status == "OK" for q in checked) and not any(d in s_introduced for d in dep_ids):
                f.compatibility_status = "COMPATIBLE"
        for o in res.orm_introduced:
            if any(c.file == o.file for c in f.affected_code) or (o.table and f.schema_object.split(".")[:2] == ["public", o.table] and o.code != "MISSING_TABLE"):
                f.evidence.append(Evidence(type="COMPATIBILITY_TEST", reference=o.file, line=o.line, schema_object=f.schema_object,
                                           verification_result="VERIFIED", detail=f"ORM model {o.model}: {o.code} - {o.detail}"))
                f.compatibility_status = "INCOMPATIBLE"

    extra: list[Finding] = []
    # breakages not attributable to an existing finding
    for q in res.queries_introduced:
        if q.dep_id in covered_deps:
            continue
        extra.append(Finding(rule_id="SS-R017", rule_name="Application SQL incompatible with migrated schema", severity=Severity.HIGH,
                             risk_category="APPLICATION_COMPATIBILITY", schema_object=q.table or "schema",
                             description=f"{q.function or q.file}:{q.line} no longer prepares against the migrated schema (SQLSTATE {q.sqlstate}): {q.message}",
                             evidence=[Evidence(type="COMPATIBILITY_TEST", reference=q.file, line=q.line, schema_object=q.table, verification_result="VERIFIED",
                                                detail=f"PREPARE failed after the migration (it succeeded before): {q.message}")],
                             verification_status="EXECUTION_VERIFIED", compatibility_status="INCOMPATIBLE",
                             severity_reason="sandbox PREPARE check", recommendation=Recommendation(summary="Update the query or add a compatibility layer before applying the migration.")))
    for st in res.statements:
        key = (st.migration_file, st.index)
        if st.status == "FAILED" and key in covered_stmts:
            continue
        if st.status == "FAILED" and st.error:
            e = st.error
            data_dep = (e.get("sqlstate") or "")[:2] in DATA_SQLSTATE_CLASSES
            extra.append(Finding(rule_id="SS-R018", rule_name="Migration statement failed in the sandbox", severity=Severity.HIGH,
                                 risk_category="MIGRATION_EXECUTION", schema_object=e.get("table") or "migration",
                                 description=f"Statement at {st.migration_file}:{st.line_start} failed (SQLSTATE {e.get('sqlstate')}): {e.get('message')}",
                                 evidence=[Evidence(type="DATABASE_EXECUTION", reference=f"sandbox:{res.backend}", line=st.line_start, statement=st.sql[:400],
                                                    verification_result="VERIFIED", detail=f"{e.get('type')}: {e.get('message')}", extra={"sqlstate": e.get("sqlstate")}),
                                           Evidence(type="SQL_STATEMENT", reference=st.migration_file, line=st.line_start, statement=st.sql[:400],
                                                    detail="failing statement")],
                                 migration_file=st.migration_file, statement_index=st.index, line=st.line_start, compatibility_status="INCOMPATIBLE",
                                 verification_status="SYNTHETIC_DATA_VERIFIED" if (data_dep and synthetic) else "EXECUTION_VERIFIED",
                                 severity_reason="sandbox execution failure"))
        elif st.status in ("BLOCKED", "MANUAL_REVIEW"):
            blocked = st.status == "BLOCKED"
            extra.append(Finding(rule_id="SS-R019", rule_name="Statement blocked by the sandbox execution policy" if blocked else "Statement requires manual review",
                                 severity=Severity.HIGH if blocked else Severity.UNVERIFIED, risk_category="SECURITY" if blocked else "ANALYSIS_LIMITATION",
                                 schema_object=st.policy.get("category", "statement"),
                                 description=f"Statement at {st.migration_file}:{st.line_start} was NOT executed: {st.note}. Category {st.policy.get('category')}.",
                                 evidence=[Evidence(type="SQL_STATEMENT", reference=st.migration_file, line=st.line_start, statement=st.sql[:400],
                                                    detail=f"policy verdict {st.policy.get('verdict')}: {st.policy.get('reason')}")],
                                 migration_file=st.migration_file, statement_index=st.index, line=st.line_start, verification_status="STATICALLY_DETERMINED" if blocked else "UNVERIFIED",
                                 severity_reason="execution policy", unverified_conditions=["Statement effects were not tested; review it manually."]))
    if res.crosscheck_status == "MISMATCH":
        extra.append(Finding(rule_id="SS-R020", rule_name="Static simulation differs from the real catalog", severity=Severity.UNVERIFIED,
                             risk_category="ANALYSIS_LIMITATION", schema_object="schema",
                             description=f"After running the migration the real catalog differs from the static simulation in {len(res.static_crosscheck)} place(s); "
                                         "static findings for these objects may be inaccurate: " + "; ".join(f"{d['change_type']} {d['object']}" for d in res.static_crosscheck[:8]),
                             evidence=[Evidence(type="STATIC_ANALYSIS", reference="static simulation vs sandbox catalog", detail=str(res.static_crosscheck[:10]))],
                             verification_status="EXECUTION_VERIFIED", severity_reason="analysis divergence",
                             unverified_conditions=["Static simulation disagreed with the database."]))
    for f in extra:
        f.analysis_id = analysis_id
        f.finalize()
        report.findings.append(f)
    for f in report.findings:
        for e in f.evidence:
            e.finding_id = f.finding_id
            e.finalize()
        score_finding(f)
    report.findings.sort(key=lambda f: (-f.severity.rank, -f.score, f.rule_id, f.migration_file or "", f.statement_index or 0))
    report.overall_severity = overall_severity(report.findings)
    report.overall_score = overall_score(report.findings)
    return report
