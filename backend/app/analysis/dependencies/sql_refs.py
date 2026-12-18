"""Extract table / column references from SQL text embedded in application code.

Uses SQLGlot's scope analysis for ``SELECT`` statements (aliases, joins, CTEs,
subqueries) and explicit handling for ``INSERT`` / ``UPDATE`` / ``DELETE``.
When an unqualified column could belong to several tables, the optional baseline
schema is used to disambiguate; if it still cannot be attributed to one table the
reference is flagged ``ambiguous`` (reported as INFERRED, never DIRECT).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import traverse_scope

from app.analysis.schema.model import DEFAULT_SCHEMA, SchemaModel, qname

logging.getLogger("sqlglot").setLevel(logging.ERROR)

DML_START = re.compile(r"^\s*(?:/\*.*?\*/\s*)*(WITH|SELECT|INSERT|UPDATE|DELETE|MERGE)\b", re.IGNORECASE | re.DOTALL)


@dataclass
class SqlRef:
    operation: str
    schema: str
    table: str
    columns: dict[str, set[str]] = field(default_factory=dict)
    star: bool = False
    ambiguous: bool = False
    notes: list[str] = field(default_factory=list)

    def add(self, col: str, role: str) -> None:
        self.columns.setdefault(col, set()).add(role)


@dataclass
class SqlAnalysis:
    kinds: list[str] = field(default_factory=list)
    refs: list[SqlRef] = field(default_factory=list)
    error: str | None = None
    param_style: str | None = None


def detect_param_style(sql: str) -> str | None:
    if re.search(r"%\(\w+\)s", sql):
        return "pyformat"
    if re.search(r"(?<!%)%s", sql):
        return "format"
    if re.search(r"(?<![:\w]):[A-Za-z_]\w*", sql):
        return "named"
    if re.search(r"\$\d+", sql):
        return "numeric"
    if "?" in sql:
        return "qmark"
    return None


def looks_like_sql(text: str) -> bool:
    """Cheap pre-filter used for stand-alone string constants (they must also *parse* as DML)."""
    if not DML_START.match(text):
        return False
    up = text.upper()
    kw = DML_START.match(text).group(1).upper()  # type: ignore[union-attr]
    if kw in ("SELECT", "WITH"):
        return " FROM " in up or "\nFROM " in up or " FROM\n" in up
    if kw == "INSERT":
        return " INTO " in up
    if kw == "UPDATE":
        return " SET " in up or "\nSET " in up
    if kw == "DELETE":
        return " FROM " in up
    return True


def _tbl(t: exp.Table) -> tuple[str, str]:
    db = t.args.get("db")
    s = (db.name if db is not None and db.args.get("quoted") else (db.name.lower() if db is not None else DEFAULT_SCHEMA))
    n = t.this.name if t.this.args.get("quoted") else t.this.name.lower()
    return s or DEFAULT_SCHEMA, n


def _cname(c: exp.Column) -> str:
    return c.this.name if c.this.args.get("quoted") else c.this.name.lower()


def _role(col: exp.Expression) -> str:
    node = col
    while node.parent is not None:
        p = node.parent
        if isinstance(p, exp.Where):
            return "where"
        if isinstance(p, exp.Join):
            return "join"
        if isinstance(p, exp.Group):
            return "group"
        if isinstance(p, exp.Having):
            return "having"
        if isinstance(p, exp.Order):
            return "order"
        if isinstance(p, exp.Returning):
            return "returning"
        if isinstance(p, (exp.Select, exp.Subquery, exp.Union)):
            break
        node = p
    return "select"


class _Collector:
    def __init__(self, schema: SchemaModel | None):
        self.schema = schema
        self.refs: dict[tuple[str, str, str], SqlRef] = {}

    def ref(self, op: str, schema: str, table: str) -> SqlRef:
        k = (op, schema, table)
        if k not in self.refs:
            self.refs[k] = SqlRef(op, schema, table)
        return self.refs[k]

    def has_column(self, schema: str, table: str, col: str) -> bool | None:
        if self.schema is None:
            return None
        t = self.schema.tables.get(qname(schema, table))
        if t is None:
            return None
        return t.column(col) is not None

    # unqualified column among several candidate tables
    def attribute(self, op: str, cands: list[tuple[str, str]], col: str, role: str) -> None:
        if len(cands) == 1:
            self.ref(op, *cands[0]).add(col, role)
            return
        matches = [c for c in cands if self.has_column(*c, col) is True]
        unknown = [c for c in cands if self.has_column(*c, col) is None]
        if len(matches) == 1 and not unknown:
            self.ref(op, *matches[0]).add(col, role)
            return
        targets = matches + unknown if (matches or unknown) else []
        for c in targets:
            r = self.ref(op, *c)
            r.add(col, role)
            r.ambiguous = True
            r.notes.append(f"column '{col}' could belong to any of {[f'{s}.{t}' for s, t in cands]}")

    # ------------------------------------------------------------------ SELECT
    def select(self, root: exp.Expression, default_op: str = "SELECT") -> None:
        for scope in traverse_scope(root):
            tables: dict[str, tuple[str, str]] = {}
            derived = 0
            for alias, src in scope.sources.items():
                if isinstance(src, exp.Table):
                    tables[alias] = _tbl(src)
                    self.ref(default_op, *tables[alias])
                else:
                    derived += 1
            outputs = set()
            if isinstance(scope.expression, exp.Select):
                outputs = {p.alias for p in scope.expression.expressions if getattr(p, "alias", "")}
                for p in scope.expression.expressions:
                    if isinstance(p, exp.Star):
                        for t in tables.values():
                            r = self.ref(default_op, *t)
                            r.star = True
                            r.add("*", "select")
            for col in scope.columns:
                role = _role(col)
                if isinstance(col.this, exp.Star):  # alias.*
                    q = col.table
                    for alias, t in tables.items():
                        if not q or alias == q:
                            r = self.ref(default_op, *t)
                            r.star = True
                            r.add("*", "select")
                    continue
                name = _cname(col)
                q = col.table
                if q:
                    t = tables.get(q)
                    if t is not None:
                        self.ref(default_op, *t).add(name, role)
                    continue
                if name in outputs and role in ("order", "group", "having"):
                    continue  # refers to an output alias
                cands = list(dict.fromkeys(tables.values()))
                if not cands:
                    continue
                if derived and len(cands) >= 1:
                    # a derived source could supply the column; only attribute when the schema confirms it
                    matches = [c for c in cands if self.has_column(*c, name) is True]
                    if not matches:
                        continue
                    self.attribute(default_op, matches, name, role)
                else:
                    self.attribute(default_op, cands, name, role)

    # ------------------------------------------------------------------ DML
    def _nested_selects(self, e: exp.Expression) -> list[exp.Expression]:
        out = []
        for s in e.find_all(exp.Select):
            anc = s.parent.find_ancestor(exp.Select) if s.parent else None
            if anc is None:
                out.append(s)
        return out

    def _own_columns(self, e: exp.Expression) -> list[exp.Column]:
        return [c for c in e.find_all(exp.Column) if c.find_ancestor(exp.Select) is None]

    def _alias_map(self, e: exp.Expression, tables: list[exp.Table]) -> dict[str, tuple[str, str]]:
        m: dict[str, tuple[str, str]] = {}
        for t in tables:
            s, n = _tbl(t)
            m[n] = (s, n)
            if t.alias:
                m[t.alias.lower() if not t.args["alias"].this.args.get("quoted") else t.alias] = (s, n)
        return m

    def dml(self, e: exp.Expression) -> None:
        if isinstance(e, exp.Insert):
            target = e.this
            cols: list[str] = []
            if isinstance(target, exp.Schema):
                cols = [i.name if i.args.get("quoted") else i.name.lower() for i in target.expressions]
                target = target.this
            s, n = _tbl(target)
            r = self.ref("INSERT", s, n)
            if cols:
                for c in cols:
                    r.add(c, "insert")
            elif not (e.args.get("expression") is None) or True:
                r.star = True
                r.add("*", "insert")
                r.notes.append("INSERT without a column list depends on column order and count")
            conflict = e.args.get("conflict")
            if conflict is not None:
                for c in conflict.find_all(exp.Column):
                    r.add(_cname(c), "conflict" if c.find_ancestor(exp.EQ) is None else "set")
                for i in conflict.args.get("conflict_keys") or []:
                    if isinstance(i, (exp.Identifier, exp.Column)):
                        r.add(i.name.lower(), "conflict")
            ret = e.args.get("returning")
            if ret is not None:
                for c in ret.find_all(exp.Column):
                    r.add(_cname(c), "returning")
            src = e.args.get("expression")
            if isinstance(src, (exp.Select, exp.Union, exp.Subquery)):
                self.select(src)
            return
        if isinstance(e, exp.Update):
            tables = [e.this] + [t for t in (e.args.get("from_") or e.args.get("from") or exp.Null()).find_all(exp.Table)]
            tables = [t for t in tables if isinstance(t, exp.Table)]
            amap = self._alias_map(e, tables)
            target = _tbl(e.this)
            r = self.ref("UPDATE", *target)
            for a in e.expressions:
                if isinstance(a, exp.EQ) and isinstance(a.this, exp.Column):
                    r.add(_cname(a.this), "set")
            self._dml_columns(e, "UPDATE", target, amap, tables, skip=lambda c: c.find_ancestor(exp.EQ) is not None
                              and c.find_ancestor(exp.EQ).parent is e and c is c.find_ancestor(exp.EQ).this)
        elif isinstance(e, exp.Delete):
            tables = [e.this] + list((e.args.get("using") or []) if isinstance(e.args.get("using"), list) else [])
            tables = [t for t in tables if isinstance(t, exp.Table)]
            amap = self._alias_map(e, tables)
            target = _tbl(e.this)
            self.ref("DELETE", *target)
            self._dml_columns(e, "DELETE", target, amap, tables, skip=lambda c: False)
        for s in self._nested_selects(e):
            self.select(s)

    def _dml_columns(self, e, op, target, amap, tables, skip) -> None:
        cands = list(dict.fromkeys(_tbl(t) for t in tables))
        for c in self._own_columns(e):
            if skip(c):
                continue
            role = _role(c)
            name = _cname(c)
            if c.table:
                t = amap.get(c.table) or amap.get(c.table.lower())
                if t:
                    self.ref(op if t == target else "SELECT", *t).add(name, role)
                continue
            if len(cands) == 1:
                self.ref(op, *cands[0]).add(name, role)
            else:
                self.attribute(op, cands, name, role)


def analyze_sql(sql: str, schema: SchemaModel | None = None) -> SqlAnalysis:
    out = SqlAnalysis(param_style=detect_param_style(sql))
    try:
        trees = sqlglot.parse(sql, dialect="postgres")
    except (SqlglotError, Exception) as ex:  # noqa: BLE001
        out.error = str(ex).splitlines()[0][:200] if str(ex) else "parse error"
        return out
    col = _Collector(schema)
    parsed_any = False
    for tree in trees:
        if tree is None:
            continue
        parsed_any = True
        try:
            if isinstance(tree, (exp.Select, exp.Union, exp.Subquery)):
                out.kinds.append("SELECT")
                col.select(tree)
            elif isinstance(tree, (exp.Insert, exp.Update, exp.Delete)):
                out.kinds.append(type(tree).__name__.upper())
                col.dml(tree)
            elif isinstance(tree, exp.Command):
                out.error = f"unsupported SQL command: {str(tree.this)[:30]}"
            elif isinstance(tree, (exp.Create, exp.Drop, exp.Alter)):
                out.kinds.append("DDL")
                for t in tree.find_all(exp.Table):
                    s, n = _tbl(t)
                    col.ref("DDL", s, n)
            elif isinstance(tree, exp.TruncateTable):
                out.kinds.append("TRUNCATE")
                for t in tree.find_all(exp.Table):
                    s_, n_ = _tbl(t)
                    col.ref("DELETE", s_, n_)
            elif isinstance(tree, (exp.Set, exp.Transaction, exp.Commit, exp.Rollback, exp.Merge, exp.Grant)):
                out.kinds.append(type(tree).__name__.upper())
            else:  # e.g. a bare identifier/alias produced from prose: not a SQL statement
                out.error = f"not a recognised SQL statement ({type(tree).__name__})"
        except Exception as ex:  # noqa: BLE001 - never crash on odd SQL
            out.error = f"analysis failed: {type(ex).__name__}: {str(ex)[:120]}"
    if not parsed_any and out.error is None:
        out.error = "empty statement"
    out.refs = list(col.refs.values())
    return out
