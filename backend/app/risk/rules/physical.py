"""SS-R008 index operations and SS-R009 table rewrites / expensive operations."""

from __future__ import annotations

from app.analysis.schema.changes import ChangeType
from app.analysis.schema.model import IndexModel
from app.risk import pg_behavior as pg
from app.risk import recommendations as rec
from app.risk.context import RiskContext
from app.risk.models import Finding, Severity
from app.risk.rules.base import LARGE_TABLE_ROWS, Rule, table_created_before, table_rows


def _size_ctx(ctx: RiskContext, sch: str, tbl: str) -> tuple[bool, list[str]]:
    rows = table_rows(ctx, sch, tbl)
    threshold = int(ctx.options.get("large_table_rows", LARGE_TABLE_ROWS))
    if rows is not None and ctx.data_provenance == "SYNTHETIC":
        # a synthetic fixture says nothing about real volume: it must neither clear a "large table" concern nor remove the caveat
        return False, [f"Production table size is unknown: the {rows} row(s) seen here are synthetic sandbox data, so the duration of the lock or rewrite "
                       "cannot be estimated."]
    if rows is None:
        return False, ["Table size is unknown, so the duration of the lock/rewrite cannot be estimated."]
    return rows >= threshold, []


class IndexOperations(Rule):
    rule_id = "SS-R008"
    name = "Index operation"
    category = "OPERATIONAL"
    description = "Index builds can block writes, concurrent builds have their own constraints, duplicate indexes waste space, and dropped indexes can remove access paths."
    severity_logic = ("Non-concurrent CREATE INDEX on an existing table -> MEDIUM (HIGH when the table is known to be large). CONCURRENTLY -> INFORMATIONAL "
                      "(note: cannot run in a transaction block). Duplicate of an existing index -> LOW. DROP INDEX -> MEDIUM when code filters/joins on its "
                      "leading column, else LOW. Locking claims are limited to documented behaviour.")

    def evaluate(self, ctx: RiskContext) -> list[Finding]:
        out = []
        existing: dict[str, list[IndexModel]] = {}
        for t in ctx.baseline.tables.values():
            existing[t.qname] = list(t.indexes)
        for ch in ctx.changes:
            if ch.change_type == ChangeType.ADD_INDEX:
                idx = IndexModel.model_validate(ch.after or {})
                sch, tbl = ch.schema_name, ch.table or ""
                tq = f"{sch}.{tbl}"
                dup = next((i for i in existing.get(tq, []) if i.signature() == idx.signature()), None)
                existing.setdefault(tq, []).append(idx)
                fresh = table_created_before(ctx, ch)
                if dup is not None:
                    out.append(self.finding(ctx, ch, Severity.LOW, ch.object_id, f"Index {idx.name} duplicates existing index {dup.name} on {tq}"
                                            f"({', '.join(idx.columns)}): same columns, uniqueness, method and predicate.", reason="duplicate index",
                                            evidence=[ctx.schema_evidence(f"{tq}#index:{dup.name}", "schema", f"existing index {dup.name} has the same definition")]))
                    continue
                if fresh:
                    continue
                conc = bool(ch.detail.get("concurrently"))
                beh = pg.create_index_lock(conc)
                large, unver = _size_ctx(ctx, sch, tbl)
                if conc:
                    sev, reason = Severity.INFORMATIONAL, "CONCURRENTLY avoids blocking writes"
                    unver = []
                else:
                    sev, reason = (Severity.HIGH, "non-concurrent index build on a large table blocks writes for the duration") if large else \
                        (Severity.MEDIUM, "non-concurrent index build blocks writes while it runs")
                desc = f"Index {idx.name} on {tq}({', '.join(idx.expressions or idx.columns)}) is created. {beh.statement}"
                ver = "STATICALLY_DETERMINED"
                if idx.unique:
                    desc += " It is UNIQUE, so the build fails if duplicate values exist."
                    dups = ctx.fact(f"duplicate_count:{ch.object_id}")
                    if dups is None:
                        unver.append("Whether duplicate values exist for the unique index is unverified.")
                    elif int(dups) > 0:
                        sev, reason, ver = Severity.CRITICAL, f"{dups} duplicate key group(s) exist; the unique index build will fail", ctx.data_status
                    else:
                        reason += "; no duplicates in the analysed data"
                out.append(self.finding(ctx, ch, sev, ch.object_id, desc, reason=reason, unverified=unver,
                                        verification=ver,  # type: ignore[arg-type]
                                        recommendation=None if conc else rec.create_index_concurrently(ctx, sch, tbl, idx.name, idx.columns, idx.unique)))
            elif ch.change_type == ChangeType.DROP_INDEX:
                sch, tbl = ch.schema_name, ch.table or ""
                b = ch.before or {}
                cols = b.get("columns") or []
                lead = cols[0] if cols else None
                sev, reason, deps, unver = Severity.LOW, "no code was found that filters or joins on the index's leading column", [], []
                if not ctx.has_repo:
                    sev, reason = Severity.UNVERIFIED, "no repository analysed"
                    unver = ["Whether application queries rely on this index is unverified."]
                elif lead:
                    u = ctx.usage_of_column(sch, tbl, lead)
                    deps = [d for d in u.refs if any(r in ("where", "join", "order") for r in d.column_roles.get(lead, []))]
                    if deps:
                        sev, reason = Severity.MEDIUM, f"{len(deps)} query location(s) filter/join/order on {lead}, which this index served"
                out.append(self.finding(ctx, ch, sev, ch.object_id, f"Index {b.get('name') or ch.object_id} on {sch}.{tbl}({', '.join(cols)}) is dropped"
                                        + (" (unique indexes also drop their uniqueness guarantee)." if b.get("unique") else "."),
                                        deps=deps, reason=reason, unverified=unver, verification="UNVERIFIED" if unver else "STATICALLY_DETERMINED"))
        return out


class TableRewritesAndExpensiveOps(Rule):
    rule_id = "SS-R009"
    name = "Table rewrite or expensive operation"
    category = "OPERATIONAL"
    description = "Some ALTER TABLE forms rewrite or scan the whole table under a strong lock. Classification uses documented PostgreSQL behaviour only."
    severity_logic = ("Only operations the PostgreSQL docs describe as rewriting/scanning are reported. MEDIUM by default; HIGH when the table is known to be "
                      "large (>= large_table_rows, default 1,000,000). Operations whose behaviour depends on version or expression volatility are reported "
                      "with certainty DEPENDS/UNKNOWN and an UNVERIFIED condition. Documented rewrite-free forms produce no finding.")

    def evaluate(self, ctx: RiskContext) -> list[Finding]:
        out = []
        for ch in ctx.changes:
            if table_created_before(ctx, ch):
                continue
            sch, tbl = ch.schema_name, ch.table or ""
            beh = None
            obj = ch.object_id
            if ch.change_type == ChangeType.ALTER_COLUMN_TYPE:
                b = pg.alter_type_rewrite(ch.detail.get("old_type", ""), ch.detail.get("new_type", ""), ch.detail.get("using"))
                if b.certainty != "DOCUMENTED":
                    beh = b
            elif ch.change_type == ChangeType.ADD_COLUMN:
                pt = ctx.proposed.find_table(f"{sch}.{tbl}")
                pc = pt.column(ch.column or "") if pt else None
                b = pg.add_column_rewrite((ch.after or {}).get("default"), ctx.pg_major, bool(pc and pc.generated_expr), bool(pc and pc.identity))
                if "rewrites the table" in b.statement and "does not rewrite" not in b.statement and "without a default" not in b.statement or b.certainty == "UNKNOWN":
                    beh = b
            elif ch.change_type == ChangeType.SET_NOT_NULL and not ch.detail.get("already_not_null"):
                bt = ctx.baseline.find_table(f"{sch}.{tbl}")
                has_chk = bool(bt and any(k.kind == "CHECK" and k.validated and (k.expression or "").lower().replace(" ", "").replace("(", "").replace(")", "")
                                          == f"{ch.column}isnotnull" for k in bt.constraints))
                b = pg.set_not_null_scan(has_chk, ctx.pg_major)
                if "scans the whole table" in b.statement:
                    beh = b
            elif ch.change_type == ChangeType.ADD_CONSTRAINT:
                kind = (ch.after or {}).get("kind", "")
                nv = bool(ch.detail.get("not_valid"))
                if kind in ("CHECK", "FOREIGN KEY", "UNIQUE", "PRIMARY KEY") and not nv:
                    beh = pg.add_constraint_validation(kind, nv)
            if beh is None:
                continue
            large, unver = _size_ctx(ctx, sch, tbl)
            sev = Severity.HIGH if large else Severity.MEDIUM
            if beh.certainty != "DOCUMENTED":
                unver = unver + [f"Behaviour is {beh.certainty.lower()}: " + beh.statement]
            desc = (f"{ch.change_type.value.replace('_', ' ').title()} on {sch}.{tbl}"
                    f"{('.' + ch.column) if ch.column else ''}: {beh.statement} (see {beh.doc})")
            out.append(self.finding(ctx, ch, sev, obj, desc, reason=("table is known to be large; " if large else "") + f"documented behaviour ({beh.certainty})",
                                    unverified=unver, verification="STATICALLY_DETERMINED" if beh.certainty == "DOCUMENTED" else "UNVERIFIED"))
        return out
