"""SS-R007 constraint changes (PK / UNIQUE / CHECK) and SS-R011 foreign-key modifications."""

from __future__ import annotations

from app.analysis.parser.types import classify_type_change
from app.analysis.schema.changes import ChangeType, SchemaChange
from app.analysis.schema.model import ConstraintModel
from app.risk import pg_behavior as pg
from app.risk import recommendations as rec
from app.risk.context import RiskContext
from app.risk.models import Finding, Severity
from app.risk.rules.base import Rule, changes_of, table_created_before


def _constraint(ch: SchemaChange) -> ConstraintModel | None:
    d = ch.after or ch.before
    if not d:
        return None
    try:
        return ConstraintModel.model_validate(d)
    except Exception:  # noqa: BLE001
        return None


class ConstraintChanges(Rule):
    rule_id = "SS-R007"
    name = "Constraint change"
    category = "DATA_VALIDITY"
    description = "Adding or dropping PRIMARY KEY, UNIQUE and CHECK constraints can fail on existing data or remove protections the application relies on."
    severity_logic = ("ADD UNIQUE/PK/CHECK (validated) on an existing table: known violating rows -> CRITICAL; known none -> LOW; unknown -> MEDIUM. "
                      "ADD ... NOT VALID -> LOW. DROP PRIMARY KEY -> HIGH; DROP UNIQUE -> MEDIUM (HIGH when code uses ON CONFLICT on the table); "
                      "DROP CHECK -> LOW. Foreign keys are handled by SS-R011.")

    def evaluate(self, ctx: RiskContext) -> list[Finding]:
        out = []
        for ch in ctx.changes:
            if ch.change_type not in (ChangeType.ADD_CONSTRAINT, ChangeType.DROP_CONSTRAINT, ChangeType.VALIDATE_CONSTRAINT):
                continue
            k = _constraint(ch)
            if k is None or k.kind == "FOREIGN KEY" or table_created_before(ctx, ch):
                continue
            sch, tbl = ch.schema_name, ch.table or ""
            obj = ch.object_id
            cols = ", ".join(k.columns) or (k.expression or "")
            unver, ev, ver = [], [], "STATICALLY_DETERMINED"
            recm = None
            if ch.change_type == ChangeType.ADD_CONSTRAINT:
                not_valid = bool(ch.detail.get("not_valid"))
                beh = pg.add_constraint_validation(k.kind, not_valid)
                key = f"{'violation' if k.kind == 'CHECK' else 'duplicate'}_count:{obj}"
                bad = ctx.fact(key)
                if not_valid:
                    sev, reason = Severity.LOW, "added NOT VALID: existing rows are not checked until VALIDATE CONSTRAINT"
                elif bad is not None:
                    if int(bad) > 0:
                        sev, reason, ver = Severity.CRITICAL, f"{bad} existing row(s) violate the constraint", ctx.data_status
                    else:
                        sev, reason, ver = Severity.LOW, "no violating rows in the analysed data", ctx.data_status
                    ev.append(ctx.schema_evidence(obj, ctx.data_source, f"violating rows at analysis time: {bad}"))
                else:
                    sev, reason, ver = Severity.MEDIUM, "existing rows may violate the constraint; data was not available to verify", "UNVERIFIED"
                    unver.append("Whether existing rows satisfy the new constraint is unverified (no baseline data).")
                if k.kind == "PRIMARY KEY" and not not_valid:
                    nullable = [c for c in k.columns if (bc := (ctx.baseline.find_table(f"{sch}.{tbl}") or None)) and bc.column(c) and bc.column(c).nullable]
                    if nullable:
                        sev = max(sev, Severity.MEDIUM, key=lambda s: s.rank)
                        reason += f"; column(s) {', '.join(nullable)} are nullable in the baseline (PRIMARY KEY implies NOT NULL)"
                desc = f"{k.kind} constraint {k.name} on {sch}.{tbl}({cols}) is added. {beh.statement}"
                if k.kind == "UNIQUE":
                    recm = rec.add_unique(ctx, sch, tbl, k.name or "uq", k.columns)
                elif k.kind == "CHECK" and not not_valid:
                    recm = rec.add_check(ctx, sch, tbl, k.name or "ck", k.expression or "true")
            elif ch.change_type == ChangeType.DROP_CONSTRAINT:
                sev, reason = {"PRIMARY KEY": (Severity.HIGH, "primary key removed: row identity, foreign keys and ORM identity mapping may depend on it"),
                               "UNIQUE": (Severity.MEDIUM, "uniqueness guarantee removed"),
                               "CHECK": (Severity.LOW, "validation rule removed")}[k.kind]
                if k.kind == "UNIQUE" and ctx.has_repo:
                    oc = [d for d in ctx.usage_of_table(sch, tbl).refs if d.sql and "on conflict" in d.sql.lower()]
                    if oc:
                        sev, reason = Severity.HIGH, "code uses INSERT ... ON CONFLICT on this table, which needs a matching unique constraint/index"
                        ev.extend(ctx.code_evidence(oc, obj))
                desc = f"{k.kind} constraint {k.name} on {sch}.{tbl}({cols}) is dropped, removing the guarantee it enforced."
                if not ctx.has_repo:
                    unver.append("Code that relies on this constraint cannot be checked (no repository analysed).")
            else:
                sev, reason = Severity.LOW, "VALIDATE CONSTRAINT checks existing rows; it can fail if invalid rows exist"
                bad = ctx.fact(f"violation_count:{obj}")
                if bad is not None and int(bad) > 0:
                    sev, reason, ver = Severity.CRITICAL, f"{bad} existing row(s) violate the constraint", ctx.data_status
                desc = f"{k.kind} constraint {k.name} on {sch}.{tbl} is validated against existing rows."
            out.append(self.finding(ctx, ch, sev, obj, desc, evidence=ev, reason=reason, unverified=unver, verification=ver,  # type: ignore[arg-type]
                                    recommendation=recm))
        return out


class ForeignKeyModifications(Rule):
    rule_id = "SS-R011"
    name = "Foreign-key modification"
    category = "REFERENTIAL_INTEGRITY"
    description = "Foreign keys must reference an existing, unique target of a compatible type and can fail validation on orphan rows."
    severity_logic = ("Missing referenced table/column, non-unique target or incompatible column types -> CRITICAL (statement fails). Known orphan rows -> "
                      "CRITICAL. ADD (validated) on an existing table with unknown data -> MEDIUM; ADD NOT VALID -> LOW (INFORMATIONAL-level note if "
                      "never validated); DROP FOREIGN KEY -> MEDIUM.")

    def evaluate(self, ctx: RiskContext) -> list[Finding]:
        out = []
        validated_later = {c.object_id for c in changes_of(ctx, ChangeType.VALIDATE_CONSTRAINT)}
        for ch in ctx.changes:
            if ch.change_type not in (ChangeType.ADD_CONSTRAINT, ChangeType.DROP_CONSTRAINT, ChangeType.VALIDATE_CONSTRAINT):
                continue
            k = _constraint(ch)
            if k is None or k.kind != "FOREIGN KEY":
                continue
            sch, tbl = ch.schema_name, ch.table or ""
            obj = ch.object_id
            fresh = table_created_before(ctx, ch)
            if ch.change_type == ChangeType.DROP_CONSTRAINT:
                if ch.detail.get("cascade") or "dropped by CASCADE" in str(ch.detail.get("reason", "")):
                    pass
                sev, reason = Severity.MEDIUM, "referential integrity between the tables is no longer enforced by the database"
                dep = []
                if ctx.has_repo:
                    rels = [(m, r) for m in ctx.usage_of_table(sch, tbl).models for r in m.relationships]
                    if rels:
                        reason += "; ORM relationships exist on this table (" + ", ".join(sorted(m.class_name for m, _ in rels)) + ")"
                out.append(self.finding(ctx, ch, sev, obj, f"Foreign key {k.name} on {sch}.{tbl}({', '.join(k.columns)}) → "
                                        f"{k.ref_qname}({', '.join(k.ref_columns)}) is dropped.", reason=reason, deps=dep))
                continue
            problems = []
            tgt = ctx.proposed.find_table(k.ref_qname or "")
            if tgt is None:
                problems.append(f"referenced table {k.ref_qname} does not exist")
            else:
                unique_sets = [tuple(c.columns) for c in tgt.constraints if c.kind in ("PRIMARY KEY", "UNIQUE")] + \
                              [tuple(i.columns) for i in tgt.indexes if i.unique and not i.predicate]
                for rc in k.ref_columns:
                    if tgt.column(rc) is None:
                        problems.append(f"referenced column {k.ref_qname}.{rc} does not exist")
                if k.ref_columns and tuple(k.ref_columns) not in unique_sets and all(tgt.column(c) for c in k.ref_columns):
                    problems.append(f"referenced columns {k.ref_qname}({', '.join(k.ref_columns)}) are not covered by a PRIMARY KEY or UNIQUE constraint")
                src = ctx.proposed.find_table(f"{sch}.{tbl}")
                if src is not None:
                    for lc, rc in zip(k.columns, k.ref_columns, strict=False):
                        a, b = src.column(lc), tgt.column(rc)
                        if a and b and a.data_type != b.data_type and classify_type_change(a.data_type, b.data_type).kind in ("CONVERSION", "UNKNOWN") \
                                and not {a.data_type, b.data_type} <= {"integer", "bigint", "smallint"}:
                            problems.append(f"column types are incompatible: {lc} is {a.data_type} but {rc} is {b.data_type}")
            orphans = ctx.fact(f"orphan_count:{obj}")
            ev, unver, ver = [], [], "STATICALLY_DETERMINED"
            not_valid = bool(ch.detail.get("not_valid")) if ch.change_type == ChangeType.ADD_CONSTRAINT else False
            if problems:
                sev, reason = Severity.CRITICAL, "; ".join(problems)
            elif ch.change_type == ChangeType.ADD_CONSTRAINT and fresh:
                continue
            elif ch.change_type == ChangeType.VALIDATE_CONSTRAINT:
                sev, reason = Severity.LOW, "VALIDATE CONSTRAINT checks existing rows (weaker lock than adding the constraint validated)"
                if orphans is not None and int(orphans) > 0:
                    sev, reason, ver = Severity.CRITICAL, f"{orphans} orphan row(s) exist; validation will fail", ctx.data_status
            elif not_valid:
                sev, reason = Severity.LOW, "added NOT VALID: new rows are checked, existing rows are not"
                if obj not in validated_later:
                    reason += "; no VALIDATE CONSTRAINT follows in this analysis, so existing rows remain unchecked"
            elif orphans is not None:
                if int(orphans) > 0:
                    sev, reason, ver = Severity.CRITICAL, f"{orphans} existing row(s) have no matching parent", ctx.data_status
                else:
                    sev, reason, ver = Severity.LOW, "no orphan rows in the analysed data", ctx.data_status
                ev.append(ctx.schema_evidence(obj, ctx.data_source, f"orphan rows at analysis time: {orphans}"))
            else:
                sev, reason, ver = Severity.MEDIUM, "existing rows may reference missing parents; data was not available to verify", "UNVERIFIED"
                unver.append("Whether existing child rows all have a matching parent is unverified (no baseline data).")
            beh = pg.add_constraint_validation("FOREIGN KEY", not_valid)
            desc = (f"Foreign key {k.name} {sch}.{tbl}({', '.join(k.columns)}) → {k.ref_qname}({', '.join(k.ref_columns)}) is "
                    f"{'validated' if ch.change_type == ChangeType.VALIDATE_CONSTRAINT else 'added'}. {beh.statement}")
            if problems:
                desc += " Problems: " + "; ".join(problems) + "."
            recm = rec.add_foreign_key(ctx, sch, tbl, k.name or "fk", k.columns, k.ref_qname or "", k.ref_columns) \
                if ch.change_type == ChangeType.ADD_CONSTRAINT and not not_valid and k.ref_qname and k.ref_columns else None
            out.append(self.finding(ctx, ch, sev, obj, desc, evidence=ev, reason=reason, unverified=unver, verification=ver, recommendation=recm))  # type: ignore[arg-type]
        return out
