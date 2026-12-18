"""Normalized internal schema model (PostgreSQL-oriented).

Every object has a stable identifier (``object_id``) that is independent of
how the schema was obtained (static SQL simulation, catalog inspection or
snapshot).  Types are stored in the canonical form PostgreSQL's
``format_type()`` produces (e.g. ``character varying(255)``) so static and
catalog-derived schemas can be compared.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

DEFAULT_SCHEMA = "public"

ConstraintKind = Literal["PRIMARY KEY", "FOREIGN KEY", "UNIQUE", "CHECK"]
SchemaSource = Literal["STATIC_SQL", "CATALOG", "SNAPSHOT", "STATIC_SIMULATION"]


def normalize_expr(expr: str | None) -> str:
    """Whitespace-collapse an SQL expression and strip redundant outer parentheses."""
    if not expr:
        return ""
    e = " ".join(expr.split())
    while e.startswith("(") and e.endswith(")"):
        depth = 0
        balanced = True
        for i, ch in enumerate(e):
            depth += ch == "("
            depth -= ch == ")"
            if depth == 0 and i < len(e) - 1:
                balanced = False
                break
        if not balanced:
            break
        e = e[1:-1].strip()
    return e


def qname(schema: str | None, name: str) -> str:
    return f"{schema or DEFAULT_SCHEMA}.{name}"


def split_qname(q: str) -> tuple[str, str]:
    if "." in q:
        s, n = q.split(".", 1)
        return s, n
    return DEFAULT_SCHEMA, q


class ColumnModel(BaseModel):
    name: str
    data_type: str
    nullable: bool = True
    default: str | None = None
    identity: Literal["ALWAYS", "BY DEFAULT"] | None = None
    generated_expr: str | None = None
    serial: bool = False  # declared with serial/bigserial/smallserial (static only)

    def object_id(self, table_id: str) -> str:
        return f"{table_id}.{self.name}"


class ConstraintModel(BaseModel):
    name: str | None = None
    name_inferred: bool = False
    kind: ConstraintKind
    columns: list[str] = Field(default_factory=list)
    expression: str | None = None  # CHECK expression (normalized SQL text)
    ref_schema: str | None = None
    ref_table: str | None = None
    ref_columns: list[str] = Field(default_factory=list)
    on_delete: str | None = None
    on_update: str | None = None
    validated: bool = True  # False => NOT VALID
    deferrable: bool = False

    @property
    def ref_qname(self) -> str | None:
        if not self.ref_table:
            return None
        return qname(self.ref_schema, self.ref_table)

    def signature(self) -> tuple:
        """Structure-only identity used to compare constraints.

        CHECK expressions are deparsed differently by SQLGlot and PostgreSQL, so CHECK
        constraints are identified by name (falling back to the normalized expression).
        """
        if self.kind == "CHECK":
            return (self.kind, self.name or normalize_expr(self.expression))
        return (self.kind, tuple(self.columns), self.ref_qname, tuple(self.ref_columns))


class IndexModel(BaseModel):
    name: str
    columns: list[str] = Field(default_factory=list)  # plain column names (best effort)
    expressions: list[str] = Field(default_factory=list)  # raw key expressions in order
    unique: bool = False
    method: str = "btree"
    predicate: str | None = None
    constraint_backed: bool = False  # created by PK/UNIQUE constraint (catalog) -> skip in diffs
    valid: bool = True
    name_inferred: bool = False

    def signature(self) -> tuple:
        return (tuple(self.expressions or self.columns), self.unique, self.method, self.predicate)


class EnumModel(BaseModel):
    schema_name: str = DEFAULT_SCHEMA
    name: str
    values: list[str] = Field(default_factory=list)

    @property
    def object_id(self) -> str:
        return f"{qname(self.schema_name, self.name)}#enum"


class SequenceModel(BaseModel):
    schema_name: str = DEFAULT_SCHEMA
    name: str
    owned_by: str | None = None  # "table.column"

    @property
    def object_id(self) -> str:
        return f"{qname(self.schema_name, self.name)}#sequence"


class ViewModel(BaseModel):
    schema_name: str = DEFAULT_SCHEMA
    name: str
    definition: str | None = None
    depends_on: list[str] = Field(default_factory=list)  # qualified table names
    materialized: bool = False
    columns_used: list[str] = Field(default_factory=list)  # "schema.table.col" (static best effort)

    @property
    def object_id(self) -> str:
        return f"{qname(self.schema_name, self.name)}#view"


class TableModel(BaseModel):
    schema_name: str = DEFAULT_SCHEMA
    name: str
    columns: list[ColumnModel] = Field(default_factory=list)
    constraints: list[ConstraintModel] = Field(default_factory=list)
    indexes: list[IndexModel] = Field(default_factory=list)

    @property
    def qname(self) -> str:
        return qname(self.schema_name, self.name)

    @property
    def object_id(self) -> str:
        return self.qname

    def column(self, name: str) -> ColumnModel | None:
        for c in self.columns:
            if c.name == name:
                return c
        return None

    def constraint(self, name: str) -> ConstraintModel | None:
        for c in self.constraints:
            if c.name == name:
                return c
        return None

    def index(self, name: str) -> IndexModel | None:
        for i in self.indexes:
            if i.name == name:
                return i
        return None

    @property
    def primary_key(self) -> ConstraintModel | None:
        for c in self.constraints:
            if c.kind == "PRIMARY KEY":
                return c
        return None

    def foreign_keys(self) -> list[ConstraintModel]:
        return [c for c in self.constraints if c.kind == "FOREIGN KEY"]


class SchemaModel(BaseModel):
    """A complete database schema snapshot."""

    database: str | None = None
    source: SchemaSource = "STATIC_SQL"
    server_version: str | None = None
    tables: dict[str, TableModel] = Field(default_factory=dict)  # key = qname
    enums: dict[str, EnumModel] = Field(default_factory=dict)  # key = qname
    sequences: dict[str, SequenceModel] = Field(default_factory=dict)
    views: dict[str, ViewModel] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)

    def table(self, name: str, schema: str | None = None) -> TableModel | None:
        return self.tables.get(qname(schema, name) if "." not in name else name)

    def find_table(self, name: str) -> TableModel | None:
        """Lookup by qualified or bare name (bare => public first, then any schema)."""
        if "." in name:
            return self.tables.get(name)
        t = self.tables.get(qname(DEFAULT_SCHEMA, name))
        if t:
            return t
        for k, v in self.tables.items():
            if v.name == name:
                return v
        return None

    def deep_copy(self) -> SchemaModel:
        return self.model_copy(deep=True)

    # --- object enumeration (stable identifiers) -------------------------
    def objects(self) -> list[dict]:
        out: list[dict] = []
        for t in self.tables.values():
            out.append({"object_id": t.object_id, "kind": "TABLE", "table": t.qname, "name": t.name,
                        "props": {"schema": t.schema_name}})
            for c in t.columns:
                out.append({"object_id": c.object_id(t.object_id), "kind": "COLUMN", "table": t.qname,
                            "name": c.name, "props": c.model_dump()})
            for k in t.constraints:
                out.append({"object_id": constraint_id(t, k), "kind": "CONSTRAINT", "table": t.qname,
                            "name": k.name or "", "props": k.model_dump()})
            for i in t.indexes:
                out.append({"object_id": f"{t.qname}#index:{i.name}", "kind": "INDEX", "table": t.qname,
                            "name": i.name, "props": i.model_dump()})
        for e in self.enums.values():
            out.append({"object_id": e.object_id, "kind": "ENUM", "table": None, "name": e.name,
                        "props": e.model_dump()})
        for s in self.sequences.values():
            out.append({"object_id": s.object_id, "kind": "SEQUENCE", "table": None, "name": s.name,
                        "props": s.model_dump()})
        for v in self.views.values():
            out.append({"object_id": v.object_id, "kind": "VIEW", "table": None, "name": v.name,
                        "props": v.model_dump()})
        return out


def constraint_id(table: TableModel, c: ConstraintModel) -> str:
    return f"{table.qname}#constraint:{c.name or '+'.join(c.columns) or c.kind}"


# --- auto naming (mirrors PostgreSQL's default constraint/index names) -----------
def _join_cols(cols: list[str]) -> str:
    return "_".join(cols)


def auto_constraint_name(table: str, kind: str, columns: list[str]) -> str:
    if kind == "PRIMARY KEY":
        return f"{table}_pkey"
    if kind == "UNIQUE":
        return f"{table}_{_join_cols(columns)}_key"
    if kind == "FOREIGN KEY":
        return f"{table}_{_join_cols(columns)}_fkey"
    if kind == "CHECK":
        return f"{table}_{columns[0]}_check" if len(columns) == 1 else f"{table}_check"
    return f"{table}_{kind.lower().replace(' ', '_')}"


def auto_index_name(table: str, columns: list[str]) -> str:
    return f"{table}_{_join_cols(columns)}_idx"
