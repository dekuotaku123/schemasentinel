"""SS-R004 type change, SS-R005 SET NOT NULL, SS-R006 added required column."""

from __future__ import annotations

from app.analysis.parser.types import classify_type_change
from app.analysis.schema.changes import ChangeType
from app.risk import pg_behavior as pg
from app.risk import recommendations as rec
from app.risk.context import RiskContext
from app.risk.models import Finding, Severity
from app.risk.rules.base import Rule, changes_of, escalate, table_created_before, table_rows


class ChangedColumnType(Rule):
    rule_id = "SS-R004"
    name = "Changed column type"
    category = "TYPE_COMPATIBILITY"
    description = "ALTER COLUMN TYPE may fail on existing values, truncate data, rewrite the table, or disagree with ORM declarations."
    severity_logic = ("Same type -> no finding. Documented widening (e.g. varchar(n) -> larger) -> LOW. Narrowing -> HIGH (existing values may not fit; "
                      "UNVERIFIED without data). Other conversions -> MEDIUM. Unknown type pair -> MEDIUM with an unverified condition. +1 level when "
                      "code writes/filters on the column and the ORM-declared type differs from the new type.")

    def evaluate(self, ctx: RiskContext) -> list[Finding]:
        out = []
        for ch in changes_of(ctx, ChangeType.ALTER_COLUMN_TYPE):
            if table_created_before(ctx, ch):
                continue
            old, new = ch.detail.get("old_type", ""), ch.detail.get("new_type", "")
            info = classify_type_change(old, new)
            if info.kind == "SAME":
                continue
            sch, tbl, col = ch.schema_name, ch.table or "", ch.column or ""
            obj = f"{sch}.{tbl}.{col}"
            using = ch.detail.get("using")
            sev = {"WIDENING": Severity.LOW, "NARROWING": Severity.HIGH, "CONVERSION": Severity.MEDIUM, "UNKNOWN": Severity.MEDIUM}[info.kind]
            reason = f"{info.kind.lower()} conversion: {info.explanation}"
            unver = []
            if info.kind in ("NARROWING", "CONVERSION", "UNKNOWN"):
                nulls_or_bad = ctx.fact(f"incompatible_count:{obj}")
                if nulls_or_bad is None:
                    unver.append("Whether existing values convert to the new type is unknown (no baseline data was analysed).")
                elif int(nulls_or_bad) > 0:
                    sev, reason = Severity.CRITICAL, f"{nulls_or_bad} existing value(s) do not convert"
            if not using and info.kind == "CONVERSION":
                unver.append("No USING clause: PostgreSQL requires an implicit or assignment cast to exist for this type pair; a sandbox run confirms it.")
            deps, notes = [], []
            if ctx.has_repo:
                u = ctx.usage_of_column(sch, tbl, col)
                deps = list(u.refs)
                mism = [(m, classify_type_change(c.data_type, new).kind) for m in u.models for c in m.columns
                        if c.column == col and c.data_type and classify_type_change(c.data_type, new).kind != "SAME"]
                if mism:
                    notes.append("ORM model declares a different type: " + ", ".join(f"{m.class_name} ({k.lower()})" for m, k in mism) + ".")
                    if deps and any(k in ("CONVERSION", "UNKNOWN") for _, k in mism):
                        sev = escalate(sev)
                        reason += "; escalated because code uses the column and the ORM-declared type is not compatible with the new type"
                if info.kind == "NARROWING" and any(d.operation in ("INSERT", "UPDATE") for d in deps):
                    notes.append("Application writes to this column are not length-checked by the database layer and may start failing.")
            else:
                unver.append("No application repository was analysed; code/ORM type compatibility is unverified.")
            rewrite = pg.alter_type_rewrite(old, new, using)
            desc = (f"Column {obj} changes type from {old} to {new} ({info.kind.lower()}). {info.explanation} Locking: {rewrite.statement} "
                    + ("; ".join(notes) if notes else ""))
            out.append(self.finding(ctx, ch, sev, obj, desc.strip(), deps=deps, reason=reason, unverified=unver,
                                    verification="UNVERIFIED" if info.kind == "UNKNOWN" else "STATICALLY_DETERMINED",
                                    recommendation=rec.alter_type(ctx, sch, tbl, col, old, new, ctx.usage_of_column(sch, tbl, col)) if info.kind != "WIDENING" else None))
        return out


class SetNotNull(Rule):
    rule_id = "SS-R005"
    name = "NOT NULL enforced on an existing column"
    category = "DATA_VALIDITY"
    description = "SET NOT NULL fails if any row holds NULL, and scans the table while holding a strong lock."
    severity_logic = ("Known NULL rows -> CRITICAL (the statement will fail). Known zero NULLs -> LOW. Earlier statement in this analysis added the "
                      "column nullable without default (existing rows are NULL) -> HIGH. Otherwise MEDIUM with an UNVERIFIED data-level condition. "
                      "HIGH when code inserts into the table without supplying the column and it has no default.")

    def evaluate(self, ctx: RiskContext) -> list[Finding]:
        out = []
        for ch in changes_of(ctx, ChangeType.SET_NOT_NULL):
            if ch.detail.get("already_not_null") or table_created_before(ctx, ch):
                continue
            sch, tbl, col = ch.schema_name, ch.table or "", ch.column or ""
            obj = f"{sch}.{tbl}.{col}"
            nulls = ctx.fact(f"null_count:{obj}")
            unver: list[str] = []
            ev = []
            ver = "STATICALLY_DETERMINED"
            added_nullable = next((c for c in ctx.changes if c.change_type == ChangeType.ADD_COLUMN and c.object_id == obj and
                                   (c.after or {}).get("nullable") and not (c.after or {}).get("default")), None)
            if nulls is not None:
                if int(nulls) > 0:
                    sev, reason, ver = Severity.CRITICAL, f"{nulls} existing row(s) hold NULL; SET NOT NULL will fail", ctx.data_status
                else:
                    sev, reason, ver = Severity.LOW, "no NULL values in the analysed data", ctx.data_status
                ev.append(ctx.schema_evidence(obj, ctx.data_source, f"NULL count at analysis time: {nulls}"))
            elif added_nullable is not None:
                sev, reason = Severity.HIGH, "the column was added nullable without a default earlier in this analysis, so pre-existing rows are NULL"
                ev.append(ctx.sql_evidence(added_nullable, "column added nullable without default") or ctx.schema_evidence(obj, "migration", "added nullable"))
            else:
                sev, reason = Severity.MEDIUM, "existing rows may contain NULL; data was not available to verify"
                unver.append("Whether any existing row contains NULL in this column is unverified (no baseline data).")
                ver = "UNVERIFIED"
            deps = []
            baseline_t = ctx.baseline.find_table(f"{sch}.{tbl}")
            bcol = baseline_t.column(col) if baseline_t else None
            if ctx.has_repo and bcol is not None and bcol.default is None:
                u = ctx.usage_of_table(sch, tbl)
                omit = [d for d in u.refs if d.operation == "INSERT" and not d.star and col not in d.columns]
                if omit:
                    sev = max(sev, Severity.HIGH, key=lambda s: s.rank)
                    reason += f"; {len(omit)} INSERT location(s) do not supply the column and it has no default"
                    deps = omit
            elif not ctx.has_repo:
                unver.append("Application inserts that omit this column cannot be checked (no repository analysed).")
            has_check = any(k.kind == "CHECK" and k.validated and (k.expression or "").replace(" ", "").lower().replace('"', "") in
                            (f"{col}isnotnull", f"({col}isnotnull)") for k in (baseline_t.constraints if baseline_t else []))
            scan = pg.set_not_null_scan(has_check, ctx.pg_major)
            desc = f"{obj} is set to NOT NULL. {scan.statement}"
            if sev == Severity.CRITICAL:
                desc += " The migration will fail until the NULL rows are fixed."
            out.append(self.finding(ctx, ch, sev, obj, desc, evidence=ev, deps=deps, reason=reason, unverified=unver, verification=ver,  # type: ignore[arg-type]
                                    recommendation=rec.set_not_null(ctx, sch, tbl, col, ctx.pg_major)))
        return out


class AddedRequiredColumn(Rule):
    rule_id = "SS-R006"
    name = "Added required column"
    category = "DATA_VALIDITY"
    description = "ADD COLUMN ... NOT NULL without a default fails when the table already has rows and breaks inserts that omit the column."
    severity_logic = ("NOT NULL, no default, not serial/identity: known rows -> CRITICAL; known empty table -> LOW; unknown -> HIGH. +HIGH floor when "
                      "code inserts omit the column. NOT NULL with a default -> INFORMATIONAL (rewrite behaviour is reported by SS-R009).")

    def evaluate(self, ctx: RiskContext) -> list[Finding]:
        out = []
        for ch in changes_of(ctx, ChangeType.ADD_COLUMN):
            if table_created_before(ctx, ch):
                continue
            sch, tbl, col = ch.schema_name, ch.table or "", ch.column or ""
            obj = f"{sch}.{tbl}.{col}"
            pt = ctx.proposed.find_table(f"{sch}.{tbl}")
            pc = pt.column(col) if pt else None
            a = ch.after or {}
            if a.get("nullable", True):
                continue
            auto = bool(pc and (pc.serial or pc.identity or pc.generated_expr))
            has_default = bool(a.get("default")) or auto
            if has_default:
                out.append(self.finding(ctx, ch, Severity.INFORMATIONAL, obj, f"Required column {obj} is added with a default, so existing rows are "
                                        "populated automatically.", reason="NOT NULL with default"))
                continue
            rows = table_rows(ctx, sch, tbl)
            unver = []
            ver = "STATICALLY_DETERMINED"
            if rows is None:
                sev, reason = Severity.HIGH, "NOT NULL without default fails if the table has any rows; row count unknown"
                unver.append("Whether the table already contains rows is unverified.")
                ver = "UNVERIFIED"
            elif rows > 0:
                sev, reason, ver = Severity.CRITICAL, f"table has {rows} existing row(s); ADD COLUMN NOT NULL without default fails", ctx.data_status
            else:
                sev, reason, ver = Severity.LOW, "table is empty in the analysed data", ctx.data_status
            deps = []
            if ctx.has_repo:
                u = ctx.usage_of_table(sch, tbl)
                omit = [d for d in u.refs if d.operation == "INSERT" and not d.star and col not in d.columns]
                if omit:
                    sev = max(sev, Severity.HIGH, key=lambda s: s.rank)
                    reason += f"; {len(omit)} INSERT location(s) will fail because they do not supply it"
                    deps = omit
            else:
                unver.append("Application inserts that omit the new column cannot be checked (no repository analysed).")
            desc = (f"Column {obj} ({a.get('data_type')}) is added as NOT NULL with no default. PostgreSQL rejects this when the table contains rows, "
                    "and application inserts that do not supply the column will fail.")
            out.append(self.finding(ctx, ch, sev, obj, desc, deps=deps, reason=reason, unverified=unver, verification=ver,  # type: ignore[arg-type]
                                    recommendation=rec.add_required_column(ctx, sch, tbl, col, a.get("data_type") or "<type>", ctx.pg_major)))
        return out
