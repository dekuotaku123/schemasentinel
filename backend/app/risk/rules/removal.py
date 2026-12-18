"""SS-R001 dropped column, SS-R002 dropped table, SS-R003 renamed column/table, SS-R010 destructive operations."""

from __future__ import annotations

from app.analysis.schema.changes import ChangeType
from app.risk import recommendations as rec
from app.risk.context import RiskContext
from app.risk.models import Finding, Severity
from app.risk.rules.base import Rule, changes_of, code_impact, escalate, table_created_before, table_rows


def _no_repo(ctx: RiskContext) -> list[str]:
    return [] if ctx.has_repo else ["No application repository was analysed, so code compatibility is unverified."]


def _possible_note(u) -> list[str]:
    n = len(u.possible)
    return [f"{n} dynamic / partially resolved SQL location(s) might also use this object and could not be resolved statically."] if n else []


class DroppedColumnUsedByCode(Rule):
    rule_id = "SS-R001"
    name = "Dropped column used by application code"
    category = "APPLICATION_COMPATIBILITY"
    description = "A DROP COLUMN removes a column that application code, queries or ORM models still reference."
    severity_logic = ("No repository -> UNVERIFIED. No reference/mapping -> LOW (UNVERIFIED if unresolved dynamic SQL touches the table). "
                      "Reference or ORM mapping -> HIGH; CRITICAL if a write names it, it is ORM-mapped and the table is loaded whole, or >=3 files use it.")

    def evaluate(self, ctx: RiskContext) -> list[Finding]:
        out = []
        for ch in changes_of(ctx, ChangeType.DROP_COLUMN):
            if table_created_before(ctx, ch):
                continue
            obj = f"{ch.schema_name}.{ch.table}.{ch.column}"
            if not ctx.has_repo:
                out.append(self.finding(ctx, ch, Severity.UNVERIFIED, obj, f"Column {obj} is dropped; no application code was analysed, so "
                                        "whether code still uses it is unknown.", verification="UNVERIFIED", unverified=_no_repo(ctx),
                                        reason="no repository analysed", recommendation=rec.drop_column(ctx, ch.schema_name, ch.table or "", ch.column or "", ctx.usage_of_column(ch.schema_name, ch.table or "", ch.column or ""))))
                continue
            u = ctx.usage_of_column(ch.schema_name, ch.table or "", ch.column or "")
            sev, reason, deps = code_impact(ctx, u)
            unver = _possible_note(u)
            ver = "STATICALLY_DETERMINED"
            if sev == Severity.LOW and u.possible:
                sev, ver, reason = Severity.UNVERIFIED, "UNVERIFIED", "no static reference found, but unresolved dynamic SQL may use the table"
            if sev == Severity.LOW:
                desc = f"Column {obj} is dropped. No static reference or ORM mapping to it was found in the analysed code."
            else:
                files = sorted({d.file for d in deps})
                desc = (f"Column {obj} is dropped but is still used by application code in {len(files)} file(s): {', '.join(files[:6])}"
                        f"{'…' if len(files) > 6 else ''}. Queries and/or ORM loads that include the column will fail after the migration.")
            f = self.finding(ctx, ch, sev, obj, desc, deps=deps, reason=reason, verification=ver, unverified=unver,  # type: ignore[arg-type]
                             recommendation=rec.drop_column(ctx, ch.schema_name, ch.table or "", ch.column or "", u))
            out.append(f)
        return out


class DroppedTableWithDependencies(Rule):
    rule_id = "SS-R002"
    name = "Dropped table with application dependencies"
    category = "APPLICATION_COMPATIBILITY"
    description = "A DROP TABLE removes a table that ORM models, raw SQL or foreign keys still depend on."
    severity_logic = ("Code reference or ORM/Core model -> CRITICAL. Only foreign keys from other tables (baseline) -> HIGH. "
                      "Nothing found -> LOW (UNVERIFIED if unresolved dynamic SQL or no repository).")

    def evaluate(self, ctx: RiskContext) -> list[Finding]:
        out = []
        for ch in changes_of(ctx, ChangeType.DROP_TABLE):
            if table_created_before(ctx, ch):
                continue
            sch, tbl = ch.schema_name, ch.table or ""
            obj = f"{sch}.{tbl}"
            fk_children = sorted({t for t, _ in ctx.fk_dependents(sch, tbl) if t != obj})
            u = ctx.usage_of_table(sch, tbl)
            deps = u.all_direct
            ev = []
            for child, k in ctx.fk_dependents(sch, tbl):
                if child != obj:
                    ev.append(ctx.schema_evidence(f"{child}#constraint:{k.name}", "baseline schema",
                                                  f"{child} has foreign key {k.name} referencing {obj}({', '.join(k.ref_columns)})"))
            if u.any:
                sev = Severity.CRITICAL
                reason = f"{len(u.refs)} query reference(s) and {len(u.models)} model(s) use the table"
            elif fk_children:
                sev, reason = Severity.HIGH, "foreign keys from other tables reference it"
            elif not ctx.has_repo:
                sev, reason = Severity.UNVERIFIED, "no repository analysed"
            elif u.possible:
                sev, reason = Severity.UNVERIFIED, "unresolved dynamic SQL may use the table"
            else:
                sev, reason = Severity.LOW, "no static references found"
            parts = []
            if u.models:
                parts.append("ORM/Core model(s) " + ", ".join(sorted(m.class_name for m in u.models)))
            if u.refs:
                parts.append(f"{len(u.refs)} query/ORM reference(s) in {len({d.file for d in u.refs})} file(s)")
            if fk_children:
                parts.append("foreign keys from " + ", ".join(fk_children))
            desc = f"Table {obj} is dropped" + (f" while still depended on by: {'; '.join(parts)}." if parts else ". No static dependency was found.")
            ver = "UNVERIFIED" if sev == Severity.UNVERIFIED else "STATICALLY_DETERMINED"
            out.append(self.finding(ctx, ch, sev, obj, desc, evidence=ev, deps=deps, reason=reason, verification=ver,  # type: ignore[arg-type]
                                    unverified=_no_repo(ctx) + _possible_note(u),
                                    recommendation=rec.drop_table(ctx, sch, tbl, u, fk_children)))
        return out


class RenamedColumn(Rule):
    rule_id = "SS-R003"
    name = "Renamed column or table"
    category = "APPLICATION_COMPATIBILITY"
    description = "A rename breaks every application version that still uses the old name."
    severity_logic = ("Uses the same formula as SS-R001 for references to the OLD name. A snapshot-diff POSSIBLE rename (drop+add that looks like a "
                      "rename) is reported at least MEDIUM with INFERRED verification; it is never treated as a confirmed rename.")

    def evaluate(self, ctx: RiskContext) -> list[Finding]:
        out = []
        for ch in changes_of(ctx, ChangeType.RENAME_COLUMN, ChangeType.POSSIBLE_RENAME_COLUMN):
            if table_created_before(ctx, ch):
                continue
            old = ch.column or (ch.before or {}).get("name") or ""
            new = (ch.after or {}).get("name") or ""
            tbl = ch.table or ""
            obj = f"{ch.schema_name}.{tbl}.{old}"
            u = ctx.usage_of_column(ch.schema_name, tbl, old) if ctx.has_repo else None
            possible = ch.change_type == ChangeType.POSSIBLE_RENAME_COLUMN
            if u is None:
                sev, reason, deps = Severity.UNVERIFIED, "no repository analysed", []
            else:
                sev, reason, deps = code_impact(ctx, u)
                if sev == Severity.LOW and u.possible:
                    sev, reason = Severity.UNVERIFIED, "unresolved dynamic SQL may use the old name"
            if possible and sev in (Severity.LOW,):
                sev = Severity.MEDIUM
            ver = "INFERRED" if possible else ("UNVERIFIED" if sev == Severity.UNVERIFIED else "STATICALLY_DETERMINED")
            what = "possibly renamed (inferred from a schema snapshot diff, confidence POSSIBLE; executed as drop+add it would lose data)" if possible \
                else "renamed"
            desc = f"Column {obj} is {what} to {new!r}."
            if deps:
                desc += f" Code still using the old name: {len({d.file for d in deps})} file(s), {len({d.function_id for d in deps})} function(s)."
            else:
                desc += " No code reference to the old name was found." if u is not None else " Code usage of the old name is unknown."
            out.append(self.finding(ctx, ch, sev, obj, desc, deps=deps, reason=reason, verification=ver,  # type: ignore[arg-type]
                                    unverified=_no_repo(ctx) + (_possible_note(u) if u else []),
                                    recommendation=rec.rename_column(ctx, ch.schema_name, tbl, old, new, u) if u is not None else
                                    rec.rename_column(ctx, ch.schema_name, tbl, old, new, ctx.usage_of_column(ch.schema_name, tbl, old))))
        for ch in changes_of(ctx, ChangeType.RENAME_TABLE):
            if table_created_before(ctx, ch):
                continue
            tbl, new = ch.table or "", (ch.after or {}).get("name", "")
            obj = f"{ch.schema_name}.{tbl}"
            u = ctx.usage_of_table(ch.schema_name, tbl) if ctx.has_repo else None
            if u is None:
                sev, reason, deps = Severity.UNVERIFIED, "no repository analysed", []
            elif u.any:
                sev, reason, deps = Severity.CRITICAL, "queries or models reference the old table name", u.all_direct
            elif u.possible:
                sev, reason, deps = Severity.UNVERIFIED, "unresolved dynamic SQL may use the old name", []
            else:
                sev, reason, deps = Severity.LOW, "no static references found", []
            desc = f"Table {obj} is renamed to {new!r}." + (f" {len(deps)} code location(s) still use the old name." if deps else "")
            out.append(self.finding(ctx, ch, sev, obj, desc, deps=deps, reason=reason,  # type: ignore[arg-type]
                                    verification="UNVERIFIED" if sev == Severity.UNVERIFIED else "STATICALLY_DETERMINED",
                                    unverified=_no_repo(ctx) + (_possible_note(u) if u else []),
                                    recommendation=None))
        return out


class DestructiveOperations(Rule):
    rule_id = "SS-R010"
    name = "Destructive operation"
    category = "DATA_LOSS"
    description = "DROP TABLE, DROP COLUMN, TRUNCATE, and broad UPDATE/DELETE statements irreversibly change or remove data."
    severity_logic = ("DROP TABLE -> HIGH; DROP COLUMN -> MEDIUM (HIGH when rows are known to exist); TRUNCATE -> HIGH (CRITICAL when other tables "
                      "reference it or code uses it); DELETE without WHERE -> HIGH, with WHERE -> MEDIUM; UPDATE without WHERE -> MEDIUM, with WHERE -> LOW, and INFORMATIONAL when the WHERE only matches NULL cells of the written columns (nothing is overwritten). "
                      "Escalated one level when application dependencies are known. Data volume is UNVERIFIED unless row counts are available.")

    def evaluate(self, ctx: RiskContext) -> list[Finding]:
        out: list[Finding] = []
        for ch in ctx.changes:
            t = ch.change_type
            if t not in (ChangeType.DROP_TABLE, ChangeType.DROP_COLUMN, ChangeType.TRUNCATE_TABLE, ChangeType.DATA_DELETE, ChangeType.DATA_UPDATE):
                continue
            if t in (ChangeType.DROP_TABLE, ChangeType.DROP_COLUMN, ChangeType.TRUNCATE_TABLE) and table_created_before(ctx, ch):
                continue
            sch, tbl = ch.schema_name, ch.table or ""
            obj = f"{sch}.{tbl}" + (f".{ch.column}" if t == ChangeType.DROP_COLUMN else "")
            rows = table_rows(ctx, sch, tbl)
            u = ctx.usage_of_table(sch, tbl) if ctx.has_repo else None
            unverified = ["The number of affected rows is unknown (no baseline data available)."] if rows is None else []
            deps = []
            cascade = bool(ch.detail.get("cascade"))
            if t == ChangeType.DROP_TABLE:
                sev, what = Severity.HIGH, "drops the table and all its data"
            elif t == ChangeType.DROP_COLUMN:
                sev, what = (Severity.HIGH if (rows or 0) > 0 else Severity.MEDIUM), "drops the column and all values stored in it"
            elif t == ChangeType.TRUNCATE_TABLE:
                sev, what = Severity.HIGH, "removes every row"
                if ctx.fk_dependents(sch, tbl) and cascade:
                    sev, what = Severity.CRITICAL, "removes every row and, via CASCADE, rows in tables that reference it"
            elif t == ChangeType.DATA_DELETE:
                hw = bool(ch.detail.get("has_where"))
                sev, what = (Severity.MEDIUM, "deletes the rows matching its WHERE clause") if hw else (Severity.HIGH, "deletes every row (no WHERE clause)")
            else:
                hw = bool(ch.detail.get("has_where"))
                cols = ", ".join(ch.detail.get("columns_written") or []) or "columns"
                fills = bool(ch.detail.get("only_fills_nulls"))
                if fills:
                    sev, what = Severity.INFORMATIONAL, f"fills NULL values in {cols}; no existing non-NULL value is overwritten"
                else:
                    sev, what = (Severity.LOW, f"overwrites {cols} for matching rows") if hw else (Severity.MEDIUM, f"overwrites {cols} on every row (no WHERE clause)")
            if u is not None and u.any and t in (ChangeType.DROP_TABLE, ChangeType.TRUNCATE_TABLE, ChangeType.DATA_DELETE):
                sev = escalate(sev)
                deps = u.all_direct
            if u is not None and t == ChangeType.DROP_COLUMN:
                cu = ctx.usage_of_column(sch, tbl, ch.column or "")
                if cu.refs or cu.model_defs:
                    sev, deps = escalate(sev), list(cu.refs) + list(cu.model_defs)
            if cascade:
                what += " (CASCADE may remove dependent objects)"
            reversible = ("It does not overwrite existing values, so no stored data is lost." if t == ChangeType.DATA_UPDATE and ch.detail.get("only_fills_nulls")
                          else "It cannot be undone by rolling back the application; only a backup restores the data.")
            desc = f"{ch.change_type.value.replace('_', ' ').title()} on {obj} {what}. {reversible}"
            ev = []
            if rows is not None:
                ev.append(ctx.schema_evidence(obj, ctx.data_source, f"row count at analysis time: {rows}"))
            if t == ChangeType.DROP_TABLE:
                recm = rec.drop_table(ctx, sch, tbl, u or ctx.usage_of_table(sch, tbl), sorted({a for a, _ in ctx.fk_dependents(sch, tbl)}))
            elif t == ChangeType.DROP_COLUMN:
                recm = rec.drop_column(ctx, sch, tbl, ch.column or "", ctx.usage_of_column(sch, tbl, ch.column or ""))
            else:
                recm = None
            out.append(self.finding(ctx, ch, sev, obj, desc, evidence=ev, deps=deps, reason="documented destructive semantics" + (
                "; escalated for known application dependencies" if deps else ""), unverified=unverified, recommendation=recm))
        return out
