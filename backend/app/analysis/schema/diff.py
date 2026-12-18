"""Snapshot-based schema comparison (before vs. after).

Unlike statement-derived changes this cannot *prove* a rename.  A dropped column
paired with an added column of the same table and compatible type is reported as
``POSSIBLE_RENAME_COLUMN`` with ``confidence="POSSIBLE"`` and never as a proven rename.
"""

from __future__ import annotations

from app.analysis.schema.changes import ChangeType, SchemaChange
from app.analysis.schema.model import ColumnModel, SchemaModel, TableModel, constraint_id


def _col(c: ColumnModel) -> dict:
    return {"data_type": c.data_type, "nullable": c.nullable, "default": c.default}


def _ch(ct: ChangeType, t: TableModel | None, object_id: str, column: str | None = None, before=None, after=None,
        confidence: str = "EXACT", schema: str | None = None, table: str | None = None, **detail) -> SchemaChange:
    return SchemaChange(change_type=ct, schema_name=(t.schema_name if t else schema) or "public",
                        table=t.name if t else table, column=column, object_id=object_id, before=before, after=after,
                        source="SNAPSHOT_DIFF", confidence=confidence,  # type: ignore[arg-type]
                        detail={k: v for k, v in detail.items() if v not in (None, False, [], {})}).finalize()


def diff_schemas(before: SchemaModel, after: SchemaModel) -> list[SchemaChange]:
    out: list[SchemaChange] = []
    for q, t in after.tables.items():
        if q not in before.tables:
            out.append(_ch(ChangeType.ADD_TABLE, t, q, after={"columns": {c.name: _col(c) for c in t.columns}}))
    for q, t in before.tables.items():
        if q not in after.tables:
            out.append(_ch(ChangeType.DROP_TABLE, t, q, before={"columns": {c.name: _col(c) for c in t.columns}}))
    for q, bt in before.tables.items():
        at = after.tables.get(q)
        if at is None:
            continue
        out.extend(_diff_table(bt, at))
    for q, e in after.enums.items():
        be = before.enums.get(q)
        if be is None:
            out.append(_ch(ChangeType.ADD_ENUM, None, e.object_id, schema=e.schema_name, after={"values": e.values}))
        elif be.values != e.values:
            added = [v for v in e.values if v not in be.values]
            removed = [v for v in be.values if v not in e.values]
            if added:
                out.append(_ch(ChangeType.ENUM_ADD_VALUE, None, e.object_id, schema=e.schema_name, before={"values": be.values},
                               after={"values": e.values}, values=added))
            if removed:
                out.append(_ch(ChangeType.ENUM_REMOVE_VALUE, None, e.object_id, schema=e.schema_name, before={"values": be.values},
                               after={"values": e.values}, values=removed))
    for q, e in before.enums.items():
        if q not in after.enums:
            out.append(_ch(ChangeType.DROP_ENUM, None, e.object_id, schema=e.schema_name, before={"values": e.values}))
    for q, v in after.views.items():
        if q not in before.views:
            out.append(_ch(ChangeType.ADD_VIEW, None, v.object_id, schema=v.schema_name, table=v.name))
    for q, v in before.views.items():
        if q not in after.views:
            out.append(_ch(ChangeType.DROP_VIEW, None, v.object_id, schema=v.schema_name, table=v.name))
    return out


def _diff_table(bt: TableModel, at: TableModel) -> list[SchemaChange]:
    out: list[SchemaChange] = []
    bcols = {c.name: c for c in bt.columns}
    acols = {c.name: c for c in at.columns}
    dropped = [n for n in bcols if n not in acols]
    added = [n for n in acols if n not in bcols]
    for n in dropped:
        out.append(_ch(ChangeType.DROP_COLUMN, bt, f"{bt.qname}.{n}", n, before=_col(bcols[n])))
    for n in added:
        out.append(_ch(ChangeType.ADD_COLUMN, at, f"{at.qname}.{n}", n, after=_col(acols[n])))
    # possible renames: unmatched dropped/added pairs with identical type, one-to-one only
    used: set[str] = set()
    for d in dropped:
        cands = [a for a in added if a not in used and acols[a].data_type == bcols[d].data_type]
        if len(cands) == 1 and sum(1 for x in dropped if bcols[x].data_type == bcols[d].data_type) == 1:
            used.add(cands[0])
            out.append(_ch(ChangeType.POSSIBLE_RENAME_COLUMN, bt, f"{bt.qname}.{d}", d, before={"name": d, **_col(bcols[d])},
                           after={"name": cands[0], **_col(acols[cands[0]])}, confidence="POSSIBLE",
                           new_object_id=f"{at.qname}.{cands[0]}",
                           note="inferred from a dropped and an added column with the same type; not proven"))
    for n, bc in bcols.items():
        ac = acols.get(n)
        if ac is None:
            continue
        oid = f"{bt.qname}.{n}"
        if bc.data_type != ac.data_type:
            out.append(_ch(ChangeType.ALTER_COLUMN_TYPE, bt, oid, n, before=_col(bc), after=_col(ac), old_type=bc.data_type,
                           new_type=ac.data_type))
        if bc.nullable and not ac.nullable:
            out.append(_ch(ChangeType.SET_NOT_NULL, bt, oid, n, before=_col(bc), after=_col(ac)))
        if not bc.nullable and ac.nullable:
            out.append(_ch(ChangeType.DROP_NOT_NULL, bt, oid, n, before=_col(bc), after=_col(ac)))
        if (bc.default is None) != (ac.default is None):
            ct = ChangeType.SET_DEFAULT if ac.default is not None else ChangeType.DROP_DEFAULT
            out.append(_ch(ct, bt, oid, n, before=_col(bc), after=_col(ac)))
    # constraints (compared by structure, not by name, so auto-generated names do not create noise)
    bsig = {k.signature(): k for k in bt.constraints}
    asig = {k.signature(): k for k in at.constraints}
    for sig, k in asig.items():
        if sig not in bsig:
            out.append(_ch(ChangeType.ADD_CONSTRAINT, at, constraint_id(at, k), k.columns[0] if len(k.columns) == 1 else None,
                           after=k.model_dump()))
        elif bsig[sig].validated != k.validated and k.validated:
            out.append(_ch(ChangeType.VALIDATE_CONSTRAINT, at, constraint_id(at, k), before=bsig[sig].model_dump(), after=k.model_dump()))
    for sig, k in bsig.items():
        if sig not in asig:
            out.append(_ch(ChangeType.DROP_CONSTRAINT, bt, constraint_id(bt, k), k.columns[0] if len(k.columns) == 1 else None,
                           before=k.model_dump()))
    # indexes (constraint-backed indexes are covered by their constraints)
    bidx = {i.signature(): i for i in bt.indexes if not i.constraint_backed}
    aidx = {i.signature(): i for i in at.indexes if not i.constraint_backed}
    for sig, i in aidx.items():
        if sig not in bidx:
            out.append(_ch(ChangeType.ADD_INDEX, at, f"{at.qname}#index:{i.name}", i.columns[0] if len(i.columns) == 1 else None,
                           after=i.model_dump()))
    for sig, i in bidx.items():
        if sig not in aidx:
            out.append(_ch(ChangeType.DROP_INDEX, bt, f"{bt.qname}#index:{i.name}", i.columns[0] if len(i.columns) == 1 else None,
                           before=i.model_dump()))
    return out
