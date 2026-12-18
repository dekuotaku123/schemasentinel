"""SS-R013..R016: migration history, unsupported/unresolved SQL, unresolved code dependencies, static-simulation failures."""

from __future__ import annotations

from app.risk.context import RiskContext
from app.risk.models import Evidence, Finding, Severity
from app.risk.rules.base import Rule


class MigrationSequenceIntegrity(Rule):
    rule_id = "SS-R013"
    name = "Migration sequence integrity"
    category = "MIGRATION_HISTORY"
    description = "Duplicate/missing/cyclic revisions, branches and ordering mismatches make the result of applying the migrations ambiguous."
    severity_logic = "ERROR -> HIGH; WARNING -> MEDIUM; MISSING_PREDECESSOR_STATE -> UNVERIFIED; INFO -> INFORMATIONAL. Migrations are never silently reordered."

    def evaluate(self, ctx: RiskContext) -> list[Finding]:
        out = []
        if ctx.sequence is None:
            return out
        files = {m.identifier: m.filename for m in ctx.migrations}
        for i in ctx.sequence.issues:
            sev = {"ERROR": Severity.HIGH, "WARNING": Severity.MEDIUM, "INFO": Severity.INFORMATIONAL}[i.severity]
            ver = "STATICALLY_DETERMINED"
            if i.code == "MISSING_PREDECESSOR_STATE":
                sev, ver = Severity.UNVERIFIED, "UNVERIFIED"
            ev = [Evidence(type="MIGRATION_HISTORY", reference=files.get(mid, mid), schema_object=mid, detail=i.message) for mid in i.migration_ids] or \
                 [Evidence(type="MIGRATION_HISTORY", reference="migration sequence", detail=i.message)]
            f = Finding(rule_id=self.rule_id, rule_name=self.name, severity=sev, risk_category=self.category,
                        schema_object=", ".join(i.migration_ids) or "migration sequence", description=f"{i.code}: {i.message}",
                        evidence=ev, verification_status=ver, migration_file=files.get(i.migration_ids[0]) if i.migration_ids else None,
                        severity_reason=f"sequence issue {i.code} ({i.severity})")
            if ctx.sequence.suggested_order and i.code == "ORDER_MISMATCH":
                f.description += " A suggested order is shown for review only; it has not been applied."
            out.append(f.finalize())
        return out


class UnsupportedOrUnresolvedSql(Rule):
    rule_id = "SS-R014"
    name = "Unsupported or unresolved migration statement"
    category = "ANALYSIS_LIMITATION"
    description = "Statements the parser cannot fully interpret (or that Alembic code generates dynamically) cannot be assessed; they are never assumed safe."
    severity_logic = "UNSUPPORTED/PARTIAL/PARSE_ERROR/unresolved statements -> UNVERIFIED (not LOW): the tool cannot rule out risk."

    def evaluate(self, ctx: RiskContext) -> list[Finding]:
        out = []
        for m in ctx.migrations:
            for s in m.statements:
                if s.support == "SUPPORTED" and not s.unresolved:
                    continue
                partial_only = s.support == "PARTIAL" and not s.unresolved and not s.error
                why = s.error or s.unsupported_reason or ("dynamically generated / not statically resolvable" if s.unresolved else "partially interpreted")
                ev = Evidence(type="SQL_STATEMENT", reference=s.migration_file, line=s.line_start, statement=" ".join(s.sql.split())[:600],
                              detail=f"{s.support}: {why}")
                f = Finding(rule_id=self.rule_id, rule_name=self.name,
                            severity=Severity.INFORMATIONAL if partial_only else Severity.UNVERIFIED, risk_category=self.category,
                            schema_object=", ".join(s.tables) or s.kind,
                            description=f"Statement ({s.kind}) at {s.migration_file}:{s.line_start} is {s.support.lower().replace('_', ' ')}: {why}. "
                                        "Its effect on the schema was not (fully) modelled, so downstream findings may be incomplete.",
                            evidence=[ev], verification_status="STATICALLY_DETERMINED" if partial_only else "UNVERIFIED", migration_file=s.migration_file,
                            statement_index=s.index, line=s.line_start, severity_reason="analysis limitation",
                            unverified_conditions=[] if partial_only else [f"Effect of this statement is unknown: {why}"])
                if partial_only:
                    f.description = (f"Statement ({s.kind}) at {s.migration_file}:{s.line_start} was interpreted by a targeted pattern matcher "
                                     "(SQLGlot produces no syntax tree for it); its modelled effect is believed correct but is verified only by a sandbox run.")
                out.append(f.finalize())
        return out


class UnresolvedApplicationDependencies(Rule):
    rule_id = "SS-R015"
    name = "Application dependencies not fully resolved"
    category = "ANALYSIS_LIMITATION"
    description = "Dynamic SQL and unparsed files mean code compatibility cannot be fully determined."
    severity_logic = "UNVERIFIED when schema-changing statements exist and either no repository was analysed or dynamic/unresolved SQL exists. INFORMATIONAL otherwise is not emitted."

    BREAKING = None  # filled lazily to avoid import cycles at module import time

    def evaluate(self, ctx: RiskContext) -> list[Finding]:
        from app.analysis.schema.changes import ChangeType as CT
        breaking = {CT.DROP_TABLE, CT.DROP_COLUMN, CT.RENAME_TABLE, CT.RENAME_COLUMN, CT.POSSIBLE_RENAME_COLUMN, CT.ALTER_COLUMN_TYPE,
                    CT.SET_NOT_NULL, CT.ADD_CONSTRAINT, CT.DROP_CONSTRAINT, CT.ENUM_RENAME_VALUE, CT.ENUM_REMOVE_VALUE, CT.DROP_ENUM,
                    CT.TRUNCATE_TABLE, CT.DROP_INDEX}
        risky = [c for c in ctx.changes if c.change_type in breaking and c.table]
        for c in ctx.changes:  # NOT NULL columns without default also matter to inserts
            if c.change_type == CT.ADD_COLUMN and not (c.after or {}).get("nullable", True) and not (c.after or {}).get("default"):
                risky.append(c)
        touched = sorted({f"{c.schema_name}.{c.table}" for c in risky})
        if not touched:
            return []
        if not ctx.has_repo:
            ev = Evidence(type="STATIC_ANALYSIS", reference="application repository", detail="no repository was provided")
            return [Finding(rule_id=self.rule_id, rule_name=self.name, severity=Severity.UNVERIFIED, risk_category=self.category,
                            schema_object=", ".join(touched[:10]), description="No application repository was analysed; the potentially breaking schema "
                            "changes could not be checked against application code.", evidence=[ev], verification_status="UNVERIFIED",
                            severity_reason="no repository", unverified_conditions=["Application compatibility is entirely unverified."]).finalize()]
        possible = {}
        for q in touched:
            sch, tbl = q.split(".", 1)
            for d in ctx.usage_of_table(sch, tbl).possible:
                possible[d.dep_id] = d
        parse_errs = ctx.repo.summary.parse_errors  # type: ignore[union-attr]
        if not possible and not parse_errs:
            return []
        deps = list(possible.values())[:25]
        return [self.finding(ctx, None, Severity.UNVERIFIED, ", ".join(touched[:10]),
                             f"{len(possible)} SQL location(s) in the application are dynamic or only partially resolved and {len(parse_errs)} Python file(s) "
                             "failed to parse; they may use the tables changed by this migration, and their compatibility cannot be determined statically.",
                             deps=deps, reason="dynamic SQL cannot be resolved statically", verification="UNVERIFIED",
                             unverified=[f"{len(possible)} unresolved dependency location(s)", *[f"parse error: {e}" for e in parse_errs[:5]]])]


class StaticSimulationIssues(Rule):
    rule_id = "SS-R016"
    name = "Migration inconsistent with preceding schema state"
    category = "MIGRATION_HISTORY"
    description = "Static simulation found a statement that refers to missing objects or conflicts with the schema state left by earlier statements."
    severity_logic = "Simulation ERROR -> HIGH (the statement would be rejected by PostgreSQL when applied in this order); WARNING -> LOW."

    def evaluate(self, ctx: RiskContext) -> list[Finding]:
        out = []
        stmts = {(s.migration_file, s.index): s for m in ctx.migrations for s in m.statements}
        for i in ctx.issues:
            s = stmts.get((i.migration_file or "", i.statement_index if i.statement_index is not None else -1))
            sev = Severity.HIGH if i.level == "ERROR" else Severity.LOW
            ev = []
            if s is not None:
                ev.append(Evidence(type="SQL_STATEMENT", reference=s.migration_file, line=s.line_start, statement=" ".join(s.sql.split())[:600],
                                   schema_object=i.object_id, detail=i.message))
            f = Finding(rule_id=self.rule_id, rule_name=self.name, severity=sev, risk_category=self.category, schema_object=i.object_id or "schema",
                        description=f"{i.code}: {i.message}", evidence=ev, verification_status="STATICALLY_DETERMINED",
                        migration_file=i.migration_file, statement_index=i.statement_index, line=i.line_start,
                        severity_reason=f"static simulation {i.level}", unverified_conditions=["Static simulation only; a sandbox run confirms whether PostgreSQL rejects it."])
            out.append(f.finalize())
        return out
