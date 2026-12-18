"""Static schema evolution: apply parsed operations to a SchemaModel.

The builder interprets each migration against the schema state that immediately
precedes it and emits exact, statement-linked :class:`SchemaChange` records.
Problems (missing tables, dependency violations, ...) are collected as
:class:`ApplyIssue` records instead of exceptions so the analysis can continue.

This is a *simulation*: it does not replace running the migration against a real
PostgreSQL instance (see ``app.sandbox``), it cross-checks against it.
"""

from __future__ import annotations

from app.analysis.parser.operations import ParsedStatement, SchemaOperation
from app.analysis.schema.changes import ApplyIssue, ChangeType, SchemaChange
from app.analysis.schema.model import (
    DEFAULT_SCHEMA,
    ColumnModel,
    ConstraintModel,
    EnumModel,
    SchemaModel,
    SequenceModel,
    TableModel,
    ViewModel,
    auto_constraint_name,
    constraint_id,
    qname,
)


def _col_summary(c: ColumnModel) -> dict:
    return {"data_type": c.data_type, "nullable": c.nullable, "default": c.default}


class SchemaBuilder:
    def __init__(self, base: SchemaModel | None = None):
        self.schema: SchemaModel = base.deep_copy() if base else SchemaModel(source="STATIC_SIMULATION")
        self.schema.source = "STATIC_SIMULATION" if base else "STATIC_SQL"
        self.changes: list[SchemaChange] = []
        self.issues: list[ApplyIssue] = []
        self._stmt: ParsedStatement | None = None

    # -- helpers -------------------------------------------------------------
    def _issue(self, code: str, message: str, object_id: str | None = None, level: str = "ERROR") -> None:
        s = self._stmt
        self.issues.append(ApplyIssue(code=code, level=level, message=message, object_id=object_id,  # type: ignore[arg-type]
                                      statement_index=s.index if s else None, migration_file=s.migration_file if s else None,
                                      line_start=s.line_start if s else None))

    def _emit(self, ct: ChangeType, schema: str | None, table: str | None, column: str | None, object_id: str,
              before: dict | None = None, after: dict | None = None, **detail) -> SchemaChange:
        s = self._stmt
        ch = SchemaChange(change_type=ct, schema_name=schema or DEFAULT_SCHEMA, table=table, column=column,
                          object_id=object_id, before=before, after=after, source="STATEMENT",
                          statement_index=s.index if s else None, migration_file=s.migration_file if s else None,
                          migration_id=s.migration_id if s else None, line_start=s.line_start if s else None,
                          detail={k: v for k, v in detail.items() if v not in (None, False, [], {})}).finalize()
        self.changes.append(ch)
        return ch

    def _table(self, schema: str | None, name: str | None, *, need: bool = True) -> TableModel | None:
        q = qname(schema, name or "")
        t = self.schema.tables.get(q)
        if t is None and need:
            self._issue("TABLE_NOT_FOUND", f"table {q} does not exist in the schema state preceding this statement", q)
        return t

    # -- public --------------------------------------------------------------
    def apply_statement(self, stmt: ParsedStatement) -> None:
        self._stmt = stmt
        if stmt.support in ("PARSE_ERROR",):
            self.schema.notes.append(f"statement {stmt.index} ({stmt.migration_file}:{stmt.line_start}) could not be parsed; "
                                     "the static schema may be incomplete")
            return
        for op in stmt.operations:
            self.apply_operation(op)
        self._stmt = None

    def apply_statements(self, stmts: list[ParsedStatement]) -> None:
        for s in stmts:
            self.apply_statement(s)

    def apply_operation(self, op: SchemaOperation) -> None:
        handler = getattr(self, f"_op_{op.op.value.lower()}", None)
        if handler is None:
            return
        handler(op)

    # -- tables --------------------------------------------------------------
    def _op_create_table(self, op: SchemaOperation) -> None:
        t = op.table_def.model_copy(deep=True) if op.table_def else None
        if t is None:
            return
        if t.qname in self.schema.tables:
            if op.if_not_exists:
                return
            self._issue("TABLE_EXISTS", f"table {t.qname} already exists", t.qname)
            return
        self.schema.tables[t.qname] = t
        for c in t.columns:
            if c.serial:
                self._add_serial_sequence(t, c)
        for k in t.constraints:
            if k.kind == "FOREIGN KEY":
                self._check_fk_target(t, k)
        self._emit(ChangeType.ADD_TABLE, t.schema_name, t.name, None, t.object_id, after={
            "columns": {c.name: _col_summary(c) for c in t.columns},
            "constraints": [{"name": k.name, "kind": k.kind, "columns": k.columns} for k in t.constraints]})

    def _add_serial_sequence(self, t: TableModel, c: ColumnModel) -> None:
        seq = SequenceModel(schema_name=t.schema_name, name=f"{t.name}_{c.name}_seq", owned_by=f"{t.name}.{c.name}")
        self.schema.sequences[qname(seq.schema_name, seq.name)] = seq

    def _dependents_of_table(self, q: str) -> tuple[list[tuple[TableModel, ConstraintModel]], list[ViewModel]]:
        fks = [(t, k) for t in self.schema.tables.values() if t.qname != q for k in t.foreign_keys() if k.ref_qname == q]
        views = [v for v in self.schema.views.values() if q in v.depends_on]
        return fks, views

    def _op_drop_table(self, op: SchemaOperation) -> None:
        for q in op.tables:
            t = self.schema.tables.get(q)
            if t is None:
                if not op.if_exists:
                    self._issue("TABLE_NOT_FOUND", f"table {q} does not exist", q)
                continue
            fks, views = self._dependents_of_table(q)
            dep_names = [f"{ft.qname}.{fk.name}" for ft, fk in fks] + [v.object_id for v in views]
            if dep_names and not op.cascade:
                self._issue("DEPENDENCY_BLOCKS", f"cannot drop table {q}: other objects depend on it ({', '.join(dep_names)})", q)
            for ft, fk in fks if op.cascade else []:
                ft.constraints.remove(fk)
                self._emit(ChangeType.DROP_CONSTRAINT, ft.schema_name, ft.name, None, constraint_id(ft, fk),
                           before=fk.model_dump(), cascade=True, reason=f"dropped by CASCADE of {q}")
            for v in views if op.cascade else []:
                self.schema.views.pop(qname(v.schema_name, v.name), None)
                self._emit(ChangeType.DROP_VIEW, v.schema_name, v.name, None, v.object_id, cascade=True)
            del self.schema.tables[q]
            for sk in [k for k, s in self.schema.sequences.items() if s.owned_by and s.owned_by.split(".")[0] == t.name
                       and s.schema_name == t.schema_name]:
                del self.schema.sequences[sk]
            self._emit(ChangeType.DROP_TABLE, t.schema_name, t.name, None, q, before={
                "columns": {c.name: _col_summary(c) for c in t.columns}}, cascade=op.cascade,
                       dependents=dep_names)

    def _op_truncate_table(self, op: SchemaOperation) -> None:
        targets = set(op.tables)
        for q in op.tables:
            t = self.schema.tables.get(q)
            if t is None:
                self._issue("TABLE_NOT_FOUND", f"table {q} does not exist", q)
                continue
            referencing = [(ft, fk) for ft, fk in self._dependents_of_table(q)[0] if ft.qname not in targets]
            if referencing and not op.cascade:
                self._issue("DEPENDENCY_BLOCKS", f"cannot truncate {q}: referenced by foreign keys on "
                            f"{', '.join(sorted({ft.qname for ft, _ in referencing}))}", q)
            self._emit(ChangeType.TRUNCATE_TABLE, t.schema_name, t.name, None, q, cascade=op.cascade)

    def _op_rename_table(self, op: SchemaOperation) -> None:
        t = self._table(op.schema_name, op.table)
        if t is None or not op.new_name:
            return
        old_q, new_q = t.qname, qname(t.schema_name, op.new_name)
        if new_q in self.schema.tables:
            self._issue("TABLE_EXISTS", f"cannot rename {old_q}: {new_q} already exists", new_q)
            return
        del self.schema.tables[old_q]
        t.name = op.new_name
        self.schema.tables[new_q] = t
        for other in self.schema.tables.values():
            for k in other.foreign_keys():
                if k.ref_qname == old_q:
                    k.ref_table = op.new_name
        for v in self.schema.views.values():
            v.depends_on = [new_q if d == old_q else d for d in v.depends_on]
        self._emit(ChangeType.RENAME_TABLE, t.schema_name, op.table, None, old_q, before={"name": op.table},
                   after={"name": op.new_name}, new_object_id=new_q)

    # -- columns ---------------------------------------------------------------
    def _op_add_column(self, op: SchemaOperation) -> None:
        t = self._table(op.schema_name, op.table)
        if t is None or op.column_def is None:
            return
        if t.column(op.column_def.name):
            if op.if_not_exists:
                return
            self._issue("COLUMN_EXISTS", f"column {t.qname}.{op.column_def.name} already exists", f"{t.qname}.{op.column_def.name}")
            return
        col = op.column_def.model_copy(deep=True)
        t.columns.append(col)
        if col.serial:
            self._add_serial_sequence(t, col)
        self._emit(ChangeType.ADD_COLUMN, t.schema_name, t.name, col.name, f"{t.qname}.{col.name}", after=_col_summary(col))

    def _view_deps_on_column(self, t: TableModel, col: str) -> list[ViewModel]:
        key = f"{t.qname}.{col}"
        return [v for v in self.schema.views.values() if key in v.columns_used or
                (t.qname in v.depends_on and not v.columns_used)]

    def _op_drop_column(self, op: SchemaOperation) -> None:
        t = self._table(op.schema_name, op.table)
        if t is None:
            return
        col = t.column(op.column or "")
        oid = f"{t.qname}.{op.column}"
        if col is None:
            if not op.if_exists:
                self._issue("COLUMN_NOT_FOUND", f"column {oid} does not exist in the preceding schema state", oid)
            return
        dropped_cons = [k for k in t.constraints if col.name in k.columns]
        dropped_idx = [i for i in t.indexes if col.name in i.columns]
        fk_in = [(ft, fk) for ft, fk in self._dependents_of_table(t.qname)[0] if col.name in fk.ref_columns]
        views = self._view_deps_on_column(t, col.name)
        blockers = [f"{ft.qname}.{fk.name}" for ft, fk in fk_in] + [v.object_id for v in views]
        if blockers and not op.cascade:
            self._issue("DEPENDENCY_BLOCKS", f"cannot drop column {oid}: dependent objects exist ({', '.join(blockers)})", oid)
        if op.cascade:
            for ft, fk in fk_in:
                ft.constraints.remove(fk)
                self._emit(ChangeType.DROP_CONSTRAINT, ft.schema_name, ft.name, None, constraint_id(ft, fk), before=fk.model_dump(),
                           cascade=True, reason=f"dropped by CASCADE of {oid}")
            for v in views:
                self.schema.views.pop(qname(v.schema_name, v.name), None)
                self._emit(ChangeType.DROP_VIEW, v.schema_name, v.name, None, v.object_id, cascade=True, reason=f"dropped by CASCADE of {oid}")
        t.columns.remove(col)
        for k in dropped_cons:
            t.constraints.remove(k)
        for i in dropped_idx:
            t.indexes.remove(i)
        self._emit(ChangeType.DROP_COLUMN, t.schema_name, t.name, col.name, oid, before=_col_summary(col), cascade=op.cascade,
                   dropped_constraints=[k.name for k in dropped_cons], dropped_indexes=[i.name for i in dropped_idx],
                   dependents=blockers)

    def _op_rename_column(self, op: SchemaOperation) -> None:
        t = self._table(op.schema_name, op.table)
        if t is None or not op.new_name:
            return
        col = t.column(op.column or "")
        oid = f"{t.qname}.{op.column}"
        if col is None:
            self._issue("COLUMN_NOT_FOUND", f"column {oid} does not exist in the preceding schema state", oid)
            return
        if t.column(op.new_name):
            self._issue("COLUMN_EXISTS", f"column {t.qname}.{op.new_name} already exists", f"{t.qname}.{op.new_name}")
            return
        old = col.name
        col.name = op.new_name
        for k in t.constraints:
            k.columns = [op.new_name if c == old else c for c in k.columns]
        for i in t.indexes:
            i.columns = [op.new_name if c == old else c for c in i.columns]
            i.expressions = [op.new_name if c == old else c for c in i.expressions]
        for ft, fk in self._dependents_of_table(t.qname)[0] + [(t, k) for k in t.foreign_keys() if k.ref_qname == t.qname]:
            fk.ref_columns = [op.new_name if c == old else c for c in fk.ref_columns]
        for v in self.schema.views.values():
            v.columns_used = [f"{t.qname}.{op.new_name}" if c == oid else c for c in v.columns_used]
        self._emit(ChangeType.RENAME_COLUMN, t.schema_name, t.name, old, oid, before={"name": old}, after={"name": op.new_name},
                   new_object_id=f"{t.qname}.{op.new_name}")

    def _with_col(self, op: SchemaOperation) -> tuple[TableModel, ColumnModel] | None:
        t = self._table(op.schema_name, op.table)
        if t is None:
            return None
        c = t.column(op.column or "")
        if c is None:
            oid = f"{t.qname}.{op.column}"
            self._issue("COLUMN_NOT_FOUND", f"column {oid} does not exist in the preceding schema state", oid)
            return None
        return t, c

    def _op_alter_column_type(self, op: SchemaOperation) -> None:
        r = self._with_col(op)
        if not r:
            return
        t, c = r
        before = _col_summary(c)
        old_type = c.data_type
        c.data_type = op.new_type or c.data_type
        c.serial = False
        self._emit(ChangeType.ALTER_COLUMN_TYPE, t.schema_name, t.name, c.name, f"{t.qname}.{c.name}", before=before,
                   after=_col_summary(c), old_type=old_type, new_type=c.data_type, using=op.using)

    def _op_set_not_null(self, op: SchemaOperation) -> None:
        r = self._with_col(op)
        if not r:
            return
        t, c = r
        before = _col_summary(c)
        c.nullable = False
        self._emit(ChangeType.SET_NOT_NULL, t.schema_name, t.name, c.name, f"{t.qname}.{c.name}", before=before, after=_col_summary(c),
                   already_not_null=before["nullable"] is False)

    def _op_drop_not_null(self, op: SchemaOperation) -> None:
        r = self._with_col(op)
        if not r:
            return
        t, c = r
        pk = t.primary_key
        if pk and c.name in pk.columns:
            self._issue("DEPENDENCY_BLOCKS", f"cannot drop NOT NULL on primary key column {t.qname}.{c.name}", f"{t.qname}.{c.name}")
            return
        before = _col_summary(c)
        c.nullable = True
        self._emit(ChangeType.DROP_NOT_NULL, t.schema_name, t.name, c.name, f"{t.qname}.{c.name}", before=before, after=_col_summary(c))

    def _op_set_default(self, op: SchemaOperation) -> None:
        r = self._with_col(op)
        if not r:
            return
        t, c = r
        before = _col_summary(c)
        c.default = op.default
        self._emit(ChangeType.SET_DEFAULT, t.schema_name, t.name, c.name, f"{t.qname}.{c.name}", before=before, after=_col_summary(c))

    def _op_drop_default(self, op: SchemaOperation) -> None:
        r = self._with_col(op)
        if not r:
            return
        t, c = r
        before = _col_summary(c)
        c.default = None
        self._emit(ChangeType.DROP_DEFAULT, t.schema_name, t.name, c.name, f"{t.qname}.{c.name}", before=before, after=_col_summary(c))

    # -- constraints -------------------------------------------------------------
    def _check_fk_target(self, t: TableModel, k: ConstraintModel) -> None:
        rt = self.schema.tables.get(k.ref_qname or "")
        if rt is None:
            if k.ref_qname != t.qname:
                self._issue("FK_TARGET_MISSING", f"foreign key {t.qname}.{k.name} references missing table {k.ref_qname}", k.ref_qname)
            return
        if not k.ref_columns:
            pk = rt.primary_key
            k.ref_columns = list(pk.columns) if pk else []
        for rc in k.ref_columns:
            if rt.column(rc) is None:
                self._issue("FK_TARGET_MISSING", f"foreign key {t.qname}.{k.name} references missing column {rt.qname}.{rc}",
                            f"{rt.qname}.{rc}")
        for c in k.columns:
            if t.column(c) is None:
                self._issue("COLUMN_NOT_FOUND", f"foreign key {t.qname}.{k.name} uses missing column {c}", f"{t.qname}.{c}")

    def _op_add_constraint(self, op: SchemaOperation) -> None:
        t = self._table(op.schema_name, op.table)
        if t is None or op.constraint is None:
            return
        k = op.constraint.model_copy(deep=True)
        if k.name is None:
            k.name = auto_constraint_name(t.name, k.kind, k.columns)
            k.name_inferred = True
        if k.name_inferred:  # avoid collisions the way PostgreSQL does (append counter)
            base, n = k.name, 1
            while t.constraint(k.name):
                n += 1
                k.name = f"{base}{n - 1}"
        elif t.constraint(k.name):
            self._issue("CONSTRAINT_EXISTS", f"constraint {k.name} already exists on {t.qname}", f"{t.qname}#constraint:{k.name}")
            return
        if op.not_valid:
            k.validated = False
        for c in k.columns:
            if k.kind != "CHECK" and t.column(c) is None:
                self._issue("COLUMN_NOT_FOUND", f"constraint {k.name} uses missing column {t.qname}.{c}", f"{t.qname}.{c}")
        if k.kind == "PRIMARY KEY":
            if t.primary_key:
                self._issue("CONSTRAINT_EXISTS", f"multiple primary keys for table {t.qname} are not allowed", t.qname)
                return
            for c in k.columns:
                col = t.column(c)
                if col:
                    col.nullable = False
        if k.kind == "FOREIGN KEY":
            self._check_fk_target(t, k)
        t.constraints.append(k)
        self._emit(ChangeType.ADD_CONSTRAINT, t.schema_name, t.name, k.columns[0] if len(k.columns) == 1 else None,
                   constraint_id(t, k), after=k.model_dump(), not_valid=op.not_valid,
                   from_column_definition=bool(op.detail and "column-level" in op.detail))

    def _op_drop_constraint(self, op: SchemaOperation) -> None:
        t = self._table(op.schema_name, op.table)
        if t is None:
            return
        k = t.constraint(op.constraint_name or "")
        if k is None:
            if not op.if_exists:
                self._issue("CONSTRAINT_NOT_FOUND", f"constraint {op.constraint_name} does not exist on {t.qname}",
                            f"{t.qname}#constraint:{op.constraint_name}")
            return
        referencing = []
        if k.kind in ("PRIMARY KEY", "UNIQUE"):
            referencing = [(ft, fk) for ft, fk in self._dependents_of_table(t.qname)[0] if set(fk.ref_columns) == set(k.columns)]
        if referencing and not op.cascade:
            self._issue("DEPENDENCY_BLOCKS", f"cannot drop constraint {k.name} on {t.qname}: foreign keys depend on it "
                        f"({', '.join(f'{ft.qname}.{fk.name}' for ft, fk in referencing)})", constraint_id(t, k))
        if op.cascade:
            for ft, fk in referencing:
                ft.constraints.remove(fk)
                self._emit(ChangeType.DROP_CONSTRAINT, ft.schema_name, ft.name, None, constraint_id(ft, fk), before=fk.model_dump(),
                           cascade=True, reason=f"dropped by CASCADE of {k.name}")
        t.constraints.remove(k)
        self._emit(ChangeType.DROP_CONSTRAINT, t.schema_name, t.name, k.columns[0] if len(k.columns) == 1 else None,
                   constraint_id(t, k), before=k.model_dump(), cascade=op.cascade,
                   dependents=[f"{ft.qname}.{fk.name}" for ft, fk in referencing])

    def _op_validate_constraint(self, op: SchemaOperation) -> None:
        t = self._table(op.schema_name, op.table)
        if t is None:
            return
        k = t.constraint(op.constraint_name or "")
        if k is None:
            self._issue("CONSTRAINT_NOT_FOUND", f"constraint {op.constraint_name} does not exist on {t.qname}")
            return
        before = k.model_dump()
        k.validated = True
        self._emit(ChangeType.VALIDATE_CONSTRAINT, t.schema_name, t.name, None, constraint_id(t, k), before=before, after=k.model_dump())

    # -- indexes ---------------------------------------------------------------------
    def _find_index(self, schema: str | None, name: str):
        for t in self.schema.tables.values():
            if t.schema_name == (schema or DEFAULT_SCHEMA):
                i = t.index(name)
                if i:
                    return t, i
        return None, None

    def _op_create_index(self, op: SchemaOperation) -> None:
        t = self._table(op.schema_name, op.table)
        if t is None or op.index is None:
            return
        idx = op.index.model_copy(deep=True)
        existing_t, existing = self._find_index(t.schema_name, idx.name)
        if existing is not None or any(k.name == idx.name for k in t.constraints):
            if op.if_not_exists:
                return
            self._issue("INDEX_EXISTS", f"relation {idx.name} already exists", f"{t.qname}#index:{idx.name}")
            return
        for c in idx.columns:
            if t.column(c) is None:
                self._issue("COLUMN_NOT_FOUND", f"index {idx.name} uses missing column {t.qname}.{c}", f"{t.qname}.{c}")
        t.indexes.append(idx)
        self._emit(ChangeType.ADD_INDEX, t.schema_name, t.name, idx.columns[0] if len(idx.columns) == 1 else None,
                   f"{t.qname}#index:{idx.name}", after=idx.model_dump(), concurrently=op.concurrently)

    def _op_drop_index(self, op: SchemaOperation) -> None:
        t, i = self._find_index(op.schema_name, op.constraint_name or "")
        if i is None:
            if not op.if_exists:
                self._issue("INDEX_NOT_FOUND", f"index {op.constraint_name} does not exist", f"{op.schema_name}.{op.constraint_name}#index")
            return
        t.indexes.remove(i)
        self._emit(ChangeType.DROP_INDEX, t.schema_name, t.name, i.columns[0] if len(i.columns) == 1 else None,
                   f"{t.qname}#index:{i.name}", before=i.model_dump(), concurrently=op.concurrently)

    def _op_rename_index(self, op: SchemaOperation) -> None:
        t, i = self._find_index(op.schema_name, op.constraint_name or "")
        if i is None:
            self._issue("INDEX_NOT_FOUND", f"index {op.constraint_name} does not exist")
            return
        old = i.name
        i.name = op.new_name or old
        self._emit(ChangeType.RENAME_INDEX, t.schema_name, t.name, None, f"{t.qname}#index:{old}", before={"name": old},
                   after={"name": i.name})

    # -- types / sequences / views ----------------------------------------------------
    def _op_create_enum(self, op: SchemaOperation) -> None:
        q = qname(op.schema_name, op.enum_name or "")
        if q in self.schema.enums:
            self._issue("TYPE_EXISTS", f"type {q} already exists", q)
            return
        e = EnumModel(schema_name=op.schema_name or DEFAULT_SCHEMA, name=op.enum_name or "", values=list(op.enum_values))
        self.schema.enums[q] = e
        self._emit(ChangeType.ADD_ENUM, e.schema_name, None, None, e.object_id, after={"values": e.values})

    def _enum_users(self, q: str) -> list[str]:
        short = q.split(".", 1)[1]
        out = []
        for t in self.schema.tables.values():
            for c in t.columns:
                if c.data_type.rstrip("[]") in (q, short):
                    out.append(f"{t.qname}.{c.name}")
        return out

    def _op_drop_enum(self, op: SchemaOperation) -> None:
        q = qname(op.schema_name, op.enum_name or "")
        e = self.schema.enums.get(q)
        if e is None:
            if not op.if_exists:
                self._issue("TYPE_NOT_FOUND", f"type {q} does not exist", q)
            return
        users = self._enum_users(q)
        if users and not op.cascade:
            self._issue("DEPENDENCY_BLOCKS", f"cannot drop type {q}: used by columns {', '.join(users)}", q)
        del self.schema.enums[q]
        self._emit(ChangeType.DROP_ENUM, e.schema_name, None, None, e.object_id, before={"values": e.values}, cascade=op.cascade,
                   dependents=users)

    def _op_alter_enum_add_value(self, op: SchemaOperation) -> None:
        q = qname(op.schema_name, op.enum_name or "")
        e = self.schema.enums.get(q)
        if e is None:
            self._issue("TYPE_NOT_FOUND", f"type {q} does not exist", q)
            return
        v = op.enum_value or ""
        if v in e.values:
            if not op.if_not_exists:
                self._issue("ENUM_VALUE_EXISTS", f"enum label '{v}' already exists in {q}", q)
            return
        before = list(e.values)
        if op.enum_position and op.enum_position[1] in e.values:
            pos = e.values.index(op.enum_position[1]) + (1 if op.enum_position[0] == "AFTER" else 0)
            e.values.insert(pos, v)
        else:
            e.values.append(v)
        self._emit(ChangeType.ENUM_ADD_VALUE, e.schema_name, None, None, e.object_id, before={"values": before},
                   after={"values": list(e.values)}, value=v)

    def _op_alter_enum_rename_value(self, op: SchemaOperation) -> None:
        q = qname(op.schema_name, op.enum_name or "")
        e = self.schema.enums.get(q)
        if e is None or (op.enum_value or "") not in e.values:
            self._issue("TYPE_NOT_FOUND", f"enum {q} or label '{op.enum_value}' does not exist", q)
            return
        before = list(e.values)
        e.values[e.values.index(op.enum_value or "")] = op.new_name or ""
        self._emit(ChangeType.ENUM_RENAME_VALUE, e.schema_name, None, None, e.object_id, before={"values": before},
                   after={"values": list(e.values)}, old_value=op.enum_value, new_value=op.new_name)

    def _op_create_sequence(self, op: SchemaOperation) -> None:
        q = qname(op.schema_name, op.table or "")
        if q in self.schema.sequences:
            if not op.if_not_exists:
                self._issue("SEQUENCE_EXISTS", f"sequence {q} already exists", q)
            return
        s = SequenceModel(schema_name=op.schema_name or DEFAULT_SCHEMA, name=op.table or "", owned_by=op.sequence_owned_by)
        self.schema.sequences[q] = s
        self._emit(ChangeType.ADD_SEQUENCE, s.schema_name, None, None, s.object_id)

    def _op_drop_sequence(self, op: SchemaOperation) -> None:
        q = qname(op.schema_name, op.table or "")
        s = self.schema.sequences.pop(q, None)
        if s is None:
            if not op.if_exists:
                self._issue("SEQUENCE_NOT_FOUND", f"sequence {q} does not exist", q)
            return
        self._emit(ChangeType.DROP_SEQUENCE, s.schema_name, None, None, s.object_id)

    def _op_create_view(self, op: SchemaOperation) -> None:
        q = qname(op.schema_name, op.table or "")
        for t in op.view_tables:
            if t not in self.schema.tables and t not in self.schema.views:
                self._issue("TABLE_NOT_FOUND", f"view {q} references missing relation {t}", t)
        v = ViewModel(schema_name=op.schema_name or DEFAULT_SCHEMA, name=op.table or "", definition=op.view_query,
                      depends_on=list(op.view_tables), columns_used=list(op.view_columns), materialized=op.detail == "materialized")
        self.schema.views[q] = v
        self._emit(ChangeType.ADD_VIEW, v.schema_name, None, None, v.object_id, after={"depends_on": v.depends_on})

    def _op_drop_view(self, op: SchemaOperation) -> None:
        q = qname(op.schema_name, op.table or "")
        v = self.schema.views.pop(q, None)
        if v is None:
            if not op.if_exists:
                self._issue("VIEW_NOT_FOUND", f"view {q} does not exist", q)
            return
        self._emit(ChangeType.DROP_VIEW, v.schema_name, v.name, None, v.object_id)

    # -- data operations -----------------------------------------------------------------
    def _data(self, ct: ChangeType, op: SchemaOperation) -> None:
        t = self._table(op.schema_name, op.table)
        q = qname(op.schema_name, op.table or "")
        self._emit(ct, op.schema_name, op.table, None, q, has_where=op.has_where, columns_written=op.columns_written, only_fills_nulls=op.only_fills_nulls,
                   table_known=t is not None)

    def _op_data_insert(self, op: SchemaOperation) -> None:
        self._data(ChangeType.DATA_INSERT, op)

    def _op_data_update(self, op: SchemaOperation) -> None:
        self._data(ChangeType.DATA_UPDATE, op)

    def _op_data_delete(self, op: SchemaOperation) -> None:
        self._data(ChangeType.DATA_DELETE, op)

    def _op_data_merge(self, op: SchemaOperation) -> None:
        self._data(ChangeType.DATA_MERGE, op)

    def _op_unsupported(self, op: SchemaOperation) -> None:
        s = self._stmt
        self.schema.notes.append(
            f"unsupported operation at statement {s.index if s else '?'} ({s.migration_file if s else '?'}:{s.line_start if s else '?'}): "
            f"{op.detail or 'unknown'}; the static schema may be incomplete")
