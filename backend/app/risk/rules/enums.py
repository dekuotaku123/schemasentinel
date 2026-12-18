"""SS-R012 enum modifications."""

from __future__ import annotations

from app.analysis.schema.changes import ChangeType
from app.risk import pg_behavior as pg
from app.risk import recommendations as rec
from app.risk.context import RiskContext
from app.risk.models import Finding, Severity
from app.risk.rules.base import Rule


class EnumModifications(Rule):
    rule_id = "SS-R012"
    name = "Enum modification"
    category = "APPLICATION_COMPATIBILITY"
    description = "Enum changes are checked against columns that use the type, ORM declarations, column defaults and insertion patterns."
    severity_logic = ("ADD VALUE (automatically safe for the database) -> LOW; MEDIUM when ORM/code uses columns of the type (application enums may need "
                      "updating) or PostgreSQL < 12. RENAME VALUE -> MEDIUM; HIGH when code uses the type's columns or a column default uses the old label. "
                      "DROP TYPE / removed value -> HIGH; CRITICAL when code references columns of the type.")

    def _columns_of(self, ctx: RiskContext, enum_q: str, schema_state) -> list[tuple[str, str]]:
        name = enum_q.split(".", 1)[1]
        out = []
        for t in schema_state.tables.values():
            for c in t.columns:
                if c.data_type in (name, enum_q, f'"{name}"'):
                    out.append((t, c))
        return out

    def evaluate(self, ctx: RiskContext) -> list[Finding]:
        out = []
        for ch in ctx.changes:
            t = ch.change_type
            if t not in (ChangeType.ENUM_ADD_VALUE, ChangeType.ENUM_RENAME_VALUE, ChangeType.ENUM_REMOVE_VALUE, ChangeType.DROP_ENUM):
                continue
            enum_q = ch.object_id.replace("#enum", "")
            ename = enum_q.split(".", 1)[1]
            users = self._columns_of(ctx, enum_q, ctx.baseline)
            if not users:
                users = self._columns_of(ctx, enum_q, ctx.proposed)
            deps, ev = [], []
            for tb, c in users:
                ev.append(ctx.schema_evidence(f"{tb.qname}.{c.name}", "schema", f"column {tb.qname}.{c.name} uses enum {enum_q}"))
                if ctx.has_repo:
                    deps.extend(d for d in ctx.usage_of_column(tb.schema_name, tb.name, c.name).refs + ctx.usage_of_column(tb.schema_name, tb.name, c.name).model_defs)
            deps = list({d.dep_id: d for d in deps}.values())
            orm_enum_cols = []
            if ctx.has_repo:
                orm_enum_cols = [(m.class_name, c.attr) for m in ctx.repo.models for c in m.columns if c.enum_name == ename]  # type: ignore[union-attr]
            unver = []
            if not ctx.has_repo:
                unver.append("ORM enum declarations and insertion patterns cannot be checked (no repository analysed).")
            else:
                unver.append("The values listed in application-side enum declarations are not compared (only that the type is used).")
            if t == ChangeType.ENUM_ADD_VALUE:
                val = ch.detail.get("value")
                sev, reason = Severity.LOW, "adding a label is additive for the database"
                if deps or orm_enum_cols:
                    sev, reason = Severity.MEDIUM, "application code/ORM uses columns of this enum; its declarations may need the new value"
                elif ctx.pg_major < 12:
                    sev, reason = Severity.MEDIUM, "before PostgreSQL 12 ALTER TYPE ... ADD VALUE cannot run inside a transaction block"
                desc = f"Label {val!r} is added to enum {enum_q}. {pg.ENUM_ADD_VALUE.statement}"
                recm = rec.enum_change(ctx, ename, False) if sev == Severity.MEDIUM else None
            elif t == ChangeType.ENUM_RENAME_VALUE:
                old, new = ch.detail.get("old_value"), ch.detail.get("new_value")
                sev, reason = Severity.MEDIUM, "renamed label"
                defaults = [f"{tb.qname}.{c.name}" for tb, c in users if c.default and f"'{old}'" in c.default]
                if defaults:
                    ev.append(ctx.schema_evidence(enum_q, "schema", "defaults reference the old label: " + ", ".join(defaults)))
                if deps or orm_enum_cols or defaults:
                    sev, reason = Severity.HIGH, "code, ORM declarations or defaults use this enum and may still use the old label"
                desc = f"Label {old!r} of enum {enum_q} is renamed to {new!r}. Code that inserts, compares or declares the old label breaks."
                recm = rec.enum_change(ctx, ename, False)
            else:
                sev, reason = Severity.HIGH, "labels/types cannot simply be removed; dependent data and code are affected"
                if deps or orm_enum_cols:
                    sev, reason = Severity.CRITICAL, "code or ORM declarations still reference the enum"
                desc = f"Enum {enum_q} {'is dropped' if t == ChangeType.DROP_ENUM else 'loses a label'}; rows or code holding removed values become invalid."
                recm = rec.enum_change(ctx, ename, True)
            if orm_enum_cols:
                ev.append(ctx.schema_evidence(enum_q, "ORM models", "ORM columns declare this enum: " + ", ".join(f"{m}.{a}" for m, a in orm_enum_cols)))
            out.append(self.finding(ctx, ch, sev, enum_q, desc, evidence=ev, deps=deps, reason=reason, unverified=unver, recommendation=recm,
                                    verification="UNVERIFIED" if not ctx.has_repo else "STATICALLY_DETERMINED"))
        return out
