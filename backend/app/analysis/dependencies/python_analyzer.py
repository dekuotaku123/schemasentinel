"""Static dependency analysis of Python application code (AST only).

Nothing from the analysed repository is imported or executed.  Supported:

* SQLAlchemy declarative models (1.x ``Column`` and 2.x ``Mapped``/``mapped_column``),
  mixins, ``__table_args__`` and Core ``Table`` definitions,
* raw SQL passed to ``text()``, ``execute``/``executemany``/``exec_driver_sql``, asyncpg
  style ``fetch*`` and pandas ``read_sql*`` (constants resolved statically),
* ORM usage: ``query``/``select``/``update``/``delete``/``insert``, ``filter_by``,
  ``.values()``, class attribute access (``User.email``), constructors, and attribute
  access on variables whose model type can be inferred (annotation / assignment),
* a conservative name/type based call graph used to find transitive callers.

Everything not statically resolvable is reported as UNRESOLVED, never guessed.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

from app.analysis.dependencies.models import (
    CallEdge,
    CodeDependency,
    FunctionInfo,
    ModelColumn,
    ModelDef,
    RepoAnalysis,
)
from app.analysis.dependencies.scanner import ScanResult, read_source
from app.analysis.dependencies.sql_refs import analyze_sql, looks_like_sql
from app.analysis.schema.model import DEFAULT_SCHEMA, SchemaModel

EXEC_METHODS = {"execute", "executemany", "exec_driver_sql", "fetch", "fetchrow", "fetchval", "read_sql", "read_sql_query",
                "mogrify", "scalar_one_sql"}
DB_LIKE_RECEIVERS = ("session", "conn", "connection", "cursor", "cur", "db", "engine", "database", "pool", "client", "tx", "txn")
STATEMENT_BUILDERS = {"select", "update", "delete", "insert", "query"}
SINGLE_TERMINALS = {"first", "one", "one_or_none", "scalar_one", "scalar_one_or_none", "scalar", "get", "get_or_404", "first_or_404"}
LIST_TERMINALS = {"all", "scalars", "fetchall"}
GENERIC_METHOD_NAMES = {
    "get", "add", "execute", "commit", "rollback", "all", "first", "filter", "query", "close", "update", "delete", "items", "append",
    "join", "format", "strip", "split", "keys", "values", "pop", "remove", "extend", "run", "start", "stop", "read", "write", "send",
    "create", "save", "load", "dump", "dumps", "loads", "find", "count", "flush", "refresh", "merge", "begin", "connect", "cursor",
    "fetchall", "fetchone", "scalar", "scalars", "one", "copy", "clear", "sort", "index", "insert", "select", "where", "order_by",
}
MAX_CANDIDATES = 6

_PY_TYPES = {"int": "integer", "str": "character varying", "bool": "boolean", "float": "double precision", "datetime": "timestamp without time zone",
             "date": "date", "Decimal": "numeric", "UUID": "uuid", "bytes": "bytea", "dict": "jsonb", "time": "time without time zone"}
_SA_TYPES = {"Integer": "integer", "INTEGER": "integer", "SmallInteger": "smallint", "BigInteger": "bigint", "Text": "text", "UnicodeText": "text",
             "Boolean": "boolean", "Date": "date", "Float": "double precision", "LargeBinary": "bytea", "UUID": "uuid", "Uuid": "uuid",
             "JSON": "json", "JSONB": "jsonb", "Interval": "interval", "Time": "time without time zone", "TEXT": "text", "BOOLEAN": "boolean",
             "BIGINT": "bigint", "SMALLINT": "smallint", "REAL": "real", "BYTEA": "bytea", "INET": "inet", "CIDR": "cidr"}


# ---------------------------------------------------------------------------
# small AST helpers
# ---------------------------------------------------------------------------
def call_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call):
        f = node.func
        if isinstance(f, ast.Attribute):
            return f.attr
        if isinstance(f, ast.Name):
            return f.id
    return None


def name_of(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def kw(call: ast.Call, name: str) -> ast.AST | None:
    for k in call.keywords:
        if k.arg == name:
            return k.value
    return None


def const_bool(node: ast.AST | None) -> bool | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, bool):
        return node.value
    return None


def is_docstring(parent_body: list[ast.stmt], node: ast.AST) -> bool:
    return bool(parent_body) and isinstance(parent_body[0], ast.Expr) and parent_body[0].value is node


@dataclass
class Resolved:
    text: str
    dynamic: bool = False
    nodes: list[ast.AST] = field(default_factory=list)  # constant nodes that contributed
    def_line: int | None = None


@dataclass
class Unit:
    rel: str
    source: str
    tree: ast.Module
    lines: list[str]
    consts: dict[str, list[ast.expr]] = field(default_factory=dict)  # module-level name -> assigned value nodes
    class_consts: dict[str, dict[str, list[ast.expr]]] = field(default_factory=dict)


@dataclass
class FuncCtx:
    unit: Unit
    qualname: str
    node: ast.AST | None
    class_name: str | None
    line: int
    end_line: int
    locals_: dict[str, list[ast.expr]] = field(default_factory=dict)
    var_types: dict[str, str] = field(default_factory=dict)
    list_types: dict[str, str] = field(default_factory=dict)
    parents: dict[int, ast.AST] = field(default_factory=dict)
    calls: list[tuple[str, str | None, str, int]] = field(default_factory=list)  # (kind, owner, name, line)

    @property
    def function_id(self) -> str:
        return f"{self.unit.rel}::{self.qualname}"


def _segment(unit: Unit, node: ast.AST, limit: int = 300) -> str:
    seg = ast.get_source_segment(unit.source, node) or ""
    seg = " ".join(seg.split())
    return seg[:limit]


# ---------------------------------------------------------------------------
# analyzer
# ---------------------------------------------------------------------------
class PythonRepoAnalyzer:
    def __init__(self, scan: ScanResult, schema: SchemaModel | None = None):
        self.scan = scan
        self.root = scan.root
        self.schema = schema
        self.units: list[Unit] = []
        self.result = RepoAnalysis(summary=scan.summary)  # type: ignore[arg-type]
        self.models: list[ModelDef] = []
        self.model_by_class: dict[str, ModelDef] = {}
        self.core_by_var: dict[str, ModelDef] = {}
        self.class_index: dict[str, list[tuple[Unit, ast.ClassDef]]] = {}
        self.funcs: dict[str, FuncCtx] = {}
        self.methods_by_name: dict[str, list[str]] = {}
        self.class_attr_types: dict[str, dict[str, str]] = {}
        self.processed_consts: set[int] = set()
        self._deps: dict[str, CodeDependency] = {}

    # ----------------------------------------------------------------- driver
    def run(self) -> RepoAnalysis:
        self._parse_units()
        self._index_classes()
        self._extract_models()
        self._collect_functions()
        for ctx in self.funcs.values():
            self._analyze_function(ctx)
        for u in self.units:  # module / class level standalone SQL strings (after function pass so used constants are skipped)
            self._standalone_strings(u)
        self._model_dependencies()
        self._call_graph()
        self.result.models = self.models
        self.result.dependencies = sorted(self._deps.values(), key=lambda d: (d.file, d.line, d.table or "", d.operation))
        self.result.functions = [FunctionInfo(function_id=c.function_id, file=c.unit.rel, qualname=c.qualname, line=c.line,
                                              end_line=c.end_line) for c in self.funcs.values() if c.qualname != "<module>"]
        return self.result

    # ----------------------------------------------------------------- phase 1
    def _parse_units(self) -> None:
        for rel in self.scan.files:
            text, sha, skip = read_source(self.root, rel)
            if text is None:
                self.result.summary.files_skipped[skip or "unreadable"] = self.result.summary.files_skipped.get(skip or "unreadable", 0) + 1
                continue
            try:
                tree = ast.parse(text, filename=str(rel))
            except (SyntaxError, ValueError, RecursionError) as ex:
                self.result.summary.parse_errors.append(f"{rel}: {type(ex).__name__}: {str(ex)[:120]}")
                self.result.code_files.append({"path": rel.as_posix(), "sha256": sha, "size": len(text), "parse_status": "ERROR"})
                continue
            u = Unit(rel.as_posix(), text, tree, text.splitlines())
            self._module_consts(u)
            self.units.append(u)
            self.result.code_files.append({"path": u.rel, "sha256": sha, "size": len(text), "parse_status": "OK"})

    def _module_consts(self, u: Unit) -> None:
        for n in u.tree.body:
            self._record_assign(n, u.consts)
            if isinstance(n, ast.ClassDef):
                d: dict[str, list[ast.expr]] = {}
                for s in n.body:
                    self._record_assign(s, d)
                u.class_consts[n.name] = d

    @staticmethod
    def _record_assign(n: ast.AST, store: dict[str, list[ast.expr]]) -> None:
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name):
                    store.setdefault(t.id, []).append(n.value)
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.value is not None:
            store.setdefault(n.target.id, []).append(n.value)

    def _index_classes(self) -> None:
        for u in self.units:
            for n in ast.walk(u.tree):
                if isinstance(n, ast.ClassDef):
                    self.class_index.setdefault(n.name, []).append((u, n))

    # ----------------------------------------------------------------- string resolution
    def resolve(self, node: ast.AST, ctx: FuncCtx | None, unit: Unit, depth: int = 0) -> list[Resolved] | None:
        """Return candidate strings or None when the node is not a (partly) static string."""
        if depth > 6:
            return None
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                return [Resolved(node.value, False, [node], node.lineno)]
            return None
        if isinstance(node, ast.JoinedStr):
            parts: list[list[Resolved]] = [[Resolved("")]]
            dyn_i = 0
            for v in node.values:
                if isinstance(v, ast.Constant):
                    parts.append([Resolved(str(v.value), False, [v])])
                elif isinstance(v, ast.FormattedValue):
                    r = self.resolve(v.value, ctx, unit, depth + 1)
                    if r:
                        parts.append(r)
                    else:
                        parts.append([Resolved(f"__dyn{dyn_i}__", True)])
                        dyn_i += 1
            return self._product(parts)
        if isinstance(node, ast.BinOp):
            if isinstance(node.op, ast.Add):
                l, r = self.resolve(node.left, ctx, unit, depth + 1), self.resolve(node.right, ctx, unit, depth + 1)
                if l is None and r is None:
                    return None
                l = l or [Resolved("__dyn0__", True)]
                r = r or [Resolved("__dyn1__", True)]
                return self._product([l, r])
            if isinstance(node.op, ast.Mod):
                l = self.resolve(node.left, ctx, unit, depth + 1)
                if l is None:
                    return None
                return [Resolved(re.sub(r"%\(\w+\)s|%s|%d", "__dyn0__", c.text), True, c.nodes, c.def_line) for c in l]
            return None
        if isinstance(node, ast.Call):
            nm = call_name(node)
            if nm in ("text", "dedent", "cleandoc", "str", "strip", "lstrip", "rstrip", "lower", "upper", "SQL", "Composed") and node.args and \
                    not (isinstance(node.func, ast.Attribute) and nm in ("strip", "lstrip", "rstrip", "lower", "upper")):
                return self.resolve(node.args[0], ctx, unit, depth + 1)
            if isinstance(node.func, ast.Attribute):
                if nm in ("strip", "lstrip", "rstrip", "lower", "upper"):
                    return self.resolve(node.func.value, ctx, unit, depth + 1)
                if nm == "format":
                    base = self.resolve(node.func.value, ctx, unit, depth + 1)
                    if base is None:
                        return None
                    return [Resolved(re.sub(r"\{[^{}]*\}", "__dyn0__", c.text), True, c.nodes, c.def_line) for c in base]
                if nm == "join" and node.args:  # " ".join([...]) of resolvable pieces
                    sep = self.resolve(node.func.value, ctx, unit, depth + 1)
                    arg = node.args[0]
                    if sep and isinstance(arg, (ast.List, ast.Tuple)):
                        pieces = [self.resolve(e, ctx, unit, depth + 1) or [Resolved("__dyn0__", True)] for e in arg.elts]
                        out = self._product([[Resolved("")], *[[Resolved(sep[0].text)] if i else [Resolved("")] for i in range(0)]])
                        prod = self._product(pieces, sep=sep[0].text)
                        return prod or out
            return None
        if isinstance(node, ast.Name):
            cands: list[ast.expr] = []
            if ctx is not None and node.id in ctx.locals_:
                cands = ctx.locals_[node.id]
            elif node.id in unit.consts:
                cands = unit.consts[node.id]
            if not cands:
                return None
            out: list[Resolved] = []
            for c in cands[:MAX_CANDIDATES]:
                r = self.resolve(c, ctx if node.id in (ctx.locals_ if ctx else {}) else None, unit, depth + 1)
                if r is None:
                    return None
                out.extend(r)
            return out[:MAX_CANDIDATES]
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            owner = node.value.id
            cls = None
            if owner in ("self", "cls") and ctx is not None:
                cls = ctx.class_name
            elif owner in unit.class_consts:
                cls = owner
            if cls and cls in unit.class_consts and node.attr in unit.class_consts[cls]:
                out = []
                for c in unit.class_consts[cls][node.attr][:MAX_CANDIDATES]:
                    r = self.resolve(c, None, unit, depth + 1)
                    if r is None:
                        return None
                    out.extend(r)
                return out
        return None

    @staticmethod
    def _product(parts: list[list[Resolved]], sep: str = "") -> list[Resolved]:
        acc = [Resolved("")]
        first = True
        for options in parts:
            nxt: list[Resolved] = []
            for a in acc:
                for o in options[:MAX_CANDIDATES]:
                    nxt.append(Resolved((a.text + (sep if not first and sep else "") + o.text), a.dynamic or o.dynamic, a.nodes + o.nodes,
                                        a.def_line or o.def_line))
            acc = nxt[:MAX_CANDIDATES]
            first = False
        return acc

    # ----------------------------------------------------------------- models
    def _extract_models(self) -> None:
        raw: dict[str, tuple[Unit, ast.ClassDef, dict]] = {}
        for u in self.units:
            for n in u.tree.body:
                if isinstance(n, ast.ClassDef):
                    info = self._scan_class(u, n)
                    raw.setdefault(n.name, (u, n, info))
                elif isinstance(n, ast.Assign) and isinstance(n.value, ast.Call) and call_name(n.value) == "Table":
                    self._core_table(u, n)

        def collect(name: str, seen: set[str]) -> list[ModelColumn]:
            if name in seen or name not in raw:
                return []
            seen.add(name)
            u, node, info = raw[name]
            cols: list[ModelColumn] = []
            for b in info["bases"]:
                cols.extend(collect(b, seen))
            cols.extend(info["columns"])
            return cols

        for name, (u, node, info) in raw.items():
            if info["abstract"]:
                continue
            if info["tablename"] is None and not info["tablename_unresolved"]:
                continue
            md = ModelDef(file=u.rel, class_name=name, line=node.lineno, columns=[], relationships=list(info["relationships"]),
                          indexes=list(info["indexes"]), constraints=list(info["constraints"]))
            merged: dict[str, ModelColumn] = {}
            for c in collect(name, set()):
                merged[c.attr] = c
            md.columns = list(merged.values())
            if info["tablename_unresolved"]:
                md.resolved = False
                md.notes.append("__tablename__ is not a static string; table cannot be resolved")
            else:
                md.table = info["tablename"]
                md.schema_name = info["schema"] or DEFAULT_SCHEMA
            md.notes.extend(info["notes"])
            if info["dynamic_columns"]:
                md.resolved = False
                md.notes.append("columns are generated dynamically (setattr/loop/declared_attr); the column list may be incomplete")
            self.models.append(md)
            self.model_by_class[name] = md
        # resolve ForeignKey(User.id) style references now that class names are known
        for md in self.models:
            for c in md.columns:
                if c.foreign_key and c.foreign_key.startswith("class:"):
                    cls, _, attr = c.foreign_key[6:].partition(".")
                    target = self.model_by_class.get(cls)
                    col = target.column_by_attr(attr) if target else None
                    c.foreign_key = f"{target.table}.{col.column if col else attr}" if target and target.table else None

    def _scan_class(self, u: Unit, node: ast.ClassDef) -> dict:
        info = {"bases": [name_of(b) or "" for b in node.bases if name_of(b) or isinstance(b, ast.Subscript)], "columns": [],
                "tablename": None, "tablename_unresolved": False, "abstract": False, "schema": None, "relationships": [],
                "indexes": [], "constraints": [], "notes": [], "dynamic_columns": False}
        info["bases"] = [b for b in info["bases"] if b]
        for st in node.body:
            if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
                tgt, val = st.targets[0].id, st.value
                ann = None
            elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
                tgt, val, ann = st.target.id, st.value, st.annotation
            else:
                if isinstance(st, (ast.For, ast.While)) or (isinstance(st, ast.Expr) and call_name(st.value) == "setattr"):
                    info["dynamic_columns"] = True
                continue
            if tgt == "__tablename__":
                r = self.resolve(val, None, u) if val is not None else None
                if r and not r[0].dynamic:
                    info["tablename"] = r[0].text
                else:
                    info["tablename_unresolved"] = True
            elif tgt == "__abstract__":
                info["abstract"] = const_bool(val) is True
            elif tgt == "__table_args__":
                self._table_args(u, val, info)
            elif tgt.startswith("__"):
                continue
            else:
                cn = call_name(val) if val is not None else None
                if cn == "relationship" or cn == "backref":
                    target = None
                    if isinstance(val, ast.Call) and val.args:
                        a0 = val.args[0]
                        target = a0.value if isinstance(a0, ast.Constant) else name_of(a0)
                    info["relationships"].append({"attr": tgt, "target": target, "line": st.lineno})
                elif cn in ("Column", "mapped_column") or (ann is not None and self._is_mapped(ann) and cn is None and val is None):
                    col = self._parse_column(u, tgt, val if isinstance(val, ast.Call) else None, ann, st.lineno)
                    info["columns"].append(col)
                elif cn == "declared_attr" or (cn is None and val is not None and isinstance(val, ast.Call) is False):
                    pass
        for st in node.body:
            if isinstance(st, ast.FunctionDef) and any(name_of(d) == "declared_attr" or call_name(d) == "declared_attr" for d in st.decorator_list):
                if st.name == "__tablename__":
                    info["tablename_unresolved"] = info["tablename"] is None
                else:
                    info["dynamic_columns"] = True
        return info

    @staticmethod
    def _is_mapped(ann: ast.AST) -> bool:
        return isinstance(ann, ast.Subscript) and name_of(ann.value) == "Mapped"

    def _table_args(self, u: Unit, val: ast.AST | None, info: dict) -> None:
        items: list[ast.AST] = []
        if isinstance(val, (ast.Tuple, ast.List)):
            items = list(val.elts)
        elif val is not None:
            items = [val]
        for it in items:
            if isinstance(it, ast.Dict):
                for k, v in zip(it.keys, it.values):
                    if isinstance(k, ast.Constant) and k.value == "schema" and isinstance(v, ast.Constant):
                        info["schema"] = str(v.value)
                continue
            nm = call_name(it)
            if not isinstance(it, ast.Call):
                continue
            strs = [a.value for a in it.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            if nm == "Index":
                info["indexes"].append({"name": strs[0] if strs else None, "columns": strs[1:], "unique": const_bool(kw(it, "unique")) is True,
                                        "line": it.lineno})
            elif nm in ("UniqueConstraint", "PrimaryKeyConstraint"):
                info["constraints"].append({"kind": "UNIQUE" if nm == "UniqueConstraint" else "PRIMARY KEY", "columns": strs, "line": it.lineno})
            elif nm == "CheckConstraint":
                info["constraints"].append({"kind": "CHECK", "columns": [], "expr": strs[0] if strs else None, "line": it.lineno})
            elif nm == "ForeignKeyConstraint" and len(it.args) >= 2:
                loc = [e.value for e in getattr(it.args[0], "elts", []) if isinstance(e, ast.Constant)]
                refs = [e.value for e in getattr(it.args[1], "elts", []) if isinstance(e, ast.Constant)]
                info["constraints"].append({"kind": "FOREIGN KEY", "columns": loc, "ref": refs, "line": it.lineno})

    def _model_type(self, node: ast.AST | None) -> tuple[str | None, str | None, bool | None]:
        """(canonical type, enum name, nullable-hint) for an SQLAlchemy type expression."""
        if node is None:
            return None, None, None
        nm = call_name(node) if isinstance(node, ast.Call) else name_of(node)
        args = node.args if isinstance(node, ast.Call) else []
        if nm in ("String", "Unicode", "VARCHAR", "CHAR"):
            n = next((a.value for a in args if isinstance(a, ast.Constant) and isinstance(a.value, int)), None)
            base = "character" if nm == "CHAR" else "character varying"
            return (f"{base}({n})" if n else (base if nm != "CHAR" else "character(1)")), None, None
        if nm in ("Numeric", "DECIMAL", "NUMERIC"):
            nums = [a.value for a in args if isinstance(a, ast.Constant) and isinstance(a.value, int)]
            return (f"numeric({','.join(map(str, nums))})" if nums else "numeric"), None, None
        if nm in ("DateTime", "TIMESTAMP"):
            tz = isinstance(node, ast.Call) and const_bool(kw(node, "timezone")) is True
            return ("timestamp with time zone" if tz else "timestamp without time zone"), None, None
        if nm == "Enum":
            name_kw = kw(node, "name") if isinstance(node, ast.Call) else None
            en = name_kw.value if isinstance(name_kw, ast.Constant) else None
            return (str(en) if en else None), (str(en) if en else None), None
        if nm == "ARRAY" and args:
            inner, _, _ = self._model_type(args[0])
            return (f"{inner}[]" if inner else None), None, None
        if nm in _SA_TYPES:
            return _SA_TYPES[nm], None, None
        return None, None, None

    def _py_annotation_type(self, ann: ast.AST | None) -> tuple[str | None, bool | None]:
        if ann is None:
            return None, None
        inner = ann.slice if isinstance(ann, ast.Subscript) and name_of(ann.value) == "Mapped" else ann
        optional = False
        if isinstance(inner, ast.Subscript) and name_of(inner.value) == "Optional":
            optional, inner = True, inner.slice
        elif isinstance(inner, ast.BinOp) and isinstance(inner.op, ast.BitOr):
            sides = [inner.left, inner.right]
            if any(isinstance(s, ast.Constant) and s.value is None for s in sides):
                optional = True
                inner = next(s for s in sides if not (isinstance(s, ast.Constant) and s.value is None))
        nm = name_of(inner) if not isinstance(inner, ast.Constant) else None
        return (_PY_TYPES.get(nm or "") if nm else None), optional

    def _parse_column(self, u: Unit, attr: str, call: ast.Call | None, ann: ast.AST | None, line: int) -> ModelColumn:
        col = ModelColumn(attr=attr, column=attr, line=line)
        type_node = None
        fk = None
        if call is not None:
            pos = list(call.args)
            if pos and isinstance(pos[0], ast.Constant) and isinstance(pos[0].value, str):
                col.column = pos[0].value
                pos = pos[1:]
            for a in pos:
                if call_name(a) == "ForeignKey" and isinstance(a, ast.Call) and a.args:
                    fk = a.args[0]
                elif type_node is None and (isinstance(a, (ast.Name, ast.Attribute)) or (isinstance(a, ast.Call) and call_name(a) not in
                                                                                       ("Sequence", "Identity", "Computed", "CheckConstraint", "FetchedValue"))):
                    type_node = a
            if type_node is None and kw(call, "type_") is not None:
                type_node = kw(call, "type_")
            nm = kw(call, "name")
            if isinstance(nm, ast.Constant) and isinstance(nm.value, str):
                col.column = nm.value
            col.primary_key = const_bool(kw(call, "primary_key")) is True
            col.unique = const_bool(kw(call, "unique")) is True
            col.indexed = const_bool(kw(call, "index")) is True
            col.has_default = any(kw(call, k) is not None for k in ("default", "server_default", "default_factory", "insert_default"))
            explicit_null = const_bool(kw(call, "nullable"))
        else:
            explicit_null = None
        dtype, enum_name, _ = self._model_type(type_node)
        py_t, optional = self._py_annotation_type(ann)
        if dtype is None and type_node is None:
            dtype = py_t
        col.data_type, col.enum_name = dtype, enum_name
        if explicit_null is not None:
            col.nullable = explicit_null
        elif col.primary_key:
            col.nullable = False
        elif ann is not None and self._is_mapped(ann):
            col.nullable = bool(optional)
        else:
            col.nullable = True
        if type_node is not None and dtype is None:
            col.resolved = False
        if fk is not None:
            if isinstance(fk, ast.Constant) and isinstance(fk.value, str):
                col.foreign_key = fk.value.split(".", 1)[-1] if fk.value.count(".") == 2 else fk.value
            elif isinstance(fk, ast.Attribute) and isinstance(fk.value, ast.Name):
                col.foreign_key = f"class:{fk.value.id}.{fk.attr}"
        return col

    def _core_table(self, u: Unit, n: ast.Assign) -> None:
        call = n.value
        assert isinstance(call, ast.Call)
        if not call.args or not isinstance(n.targets[0], ast.Name):
            return
        r = self.resolve(call.args[0], None, u)
        var = n.targets[0].id
        md = ModelDef(file=u.rel, class_name=var, kind="CORE_TABLE", var_name=var, line=n.lineno)
        if not r or r[0].dynamic:
            md.resolved = False
            md.notes.append("Table name is not a static string")
        else:
            md.table = r[0].text
        for a in call.args[1:]:
            if call_name(a) == "Column" and isinstance(a, ast.Call):
                if a.args and isinstance(a.args[0], ast.Constant) and isinstance(a.args[0].value, str):
                    c = self._parse_column(u, a.args[0].value, a, None, a.lineno)
                    c.attr = c.column
                    md.columns.append(c)
        sch = kw(call, "schema")
        if isinstance(sch, ast.Constant) and isinstance(sch.value, str):
            md.schema_name = sch.value
        self.models.append(md)
        self.core_by_var[var] = md

    # ----------------------------------------------------------------- functions
    def _collect_functions(self) -> None:
        for u in self.units:
            mod = FuncCtx(u, "<module>", None, None, 1, len(u.lines))
            self.funcs[mod.function_id] = mod

            def walk(body: list[ast.stmt], prefix: str, cls: str | None) -> None:
                for n in body:
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        q = f"{prefix}{n.name}"
                        ctx = FuncCtx(u, q, n, cls, n.lineno, getattr(n, "end_lineno", n.lineno) or n.lineno)
                        self.funcs[ctx.function_id] = ctx
                        self.methods_by_name.setdefault(n.name, []).append(ctx.function_id)
                        walk(n.body, q + ".", cls)
                    elif isinstance(n, ast.ClassDef):
                        q = f"{prefix}{n.name}"
                        ctx = FuncCtx(u, f"{q}.<class>", n, n.name, n.lineno, getattr(n, "end_lineno", n.lineno) or n.lineno)
                        self.funcs[ctx.function_id] = ctx
                        walk(n.body, q + ".", n.name)
                        self._init_attr_types(u, n)

            walk(u.tree.body, "", None)

    def _init_attr_types(self, u: Unit, cls: ast.ClassDef) -> None:
        for st in cls.body:
            if isinstance(st, ast.FunctionDef) and st.name == "__init__":
                ann: dict[str, str] = {}
                for a in st.args.args + st.args.kwonlyargs:
                    t = self._ann_class(a.annotation)
                    if t:
                        ann[a.arg] = t
                for n in ast.walk(st):
                    if isinstance(n, (ast.Assign, ast.AnnAssign)):
                        tgts = n.targets if isinstance(n, ast.Assign) else [n.target]
                        val = n.value
                        for t in tgts:
                            if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self" and val is not None:
                                typ = None
                                if isinstance(val, ast.Call) and name_of(val.func) in self.class_index:
                                    typ = name_of(val.func)
                                elif isinstance(val, ast.Name) and val.id in ann:
                                    typ = ann[val.id]
                                elif isinstance(n, ast.AnnAssign):
                                    typ = self._ann_class(n.annotation)
                                if typ:
                                    self.class_attr_types.setdefault(cls.name, {})[t.attr] = typ

    def _ann_class(self, ann: ast.AST | None) -> str | None:
        if ann is None:
            return None
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            nm = ann.value.split("[")[0].split(".")[-1]
            return nm if nm in self.class_index else None
        if isinstance(ann, ast.Subscript):
            if name_of(ann.value) in ("Optional", "Union"):
                inner = ann.slice
                if isinstance(inner, ast.Tuple):
                    for e in inner.elts:
                        r = self._ann_class(e)
                        if r:
                            return r
                    return None
                return self._ann_class(inner)
            return None
        if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
            return self._ann_class(ann.left) or self._ann_class(ann.right)
        nm = name_of(ann)
        return nm if nm in self.class_index else None

    # ----------------------------------------------------------------- per function analysis
    def _body_nodes(self, ctx: FuncCtx):
        """Yield nodes belonging to this function only (not nested defs/classes, annotations or docstrings)."""
        if ctx.node is None:
            body = [n for n in ctx.unit.tree.body if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
        elif isinstance(ctx.node, ast.ClassDef):
            body = [n for n in ctx.node.body if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
        else:
            body = list(ctx.node.body)
        stack: list[ast.AST] = list(reversed(body))
        first = True
        while stack:
            n = stack.pop()
            if first and isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
                first = False
                continue
            first = False
            yield n
            for f, v in ast.iter_fields(n):
                if f in ("annotation", "returns", "decorator_list", "type_comment"):
                    continue
                if isinstance(v, list):
                    for c in reversed(v):
                        if isinstance(c, ast.AST) and not isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                            stack.append(c)
                elif isinstance(v, ast.AST) and not isinstance(v, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    stack.append(v)

    def _prepare(self, ctx: FuncCtx) -> list[ast.AST]:
        nodes = list(self._body_nodes(ctx))
        for n in nodes:
            for c in ast.iter_child_nodes(n):
                ctx.parents[id(c)] = n
        # parameters
        if isinstance(ctx.node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for a in ctx.node.args.posonlyargs + ctx.node.args.args + ctx.node.args.kwonlyargs:
                t = self._ann_class(a.annotation)
                if t:
                    ctx.var_types[a.arg] = t
            if ctx.class_name:
                ctx.var_types["self"] = ctx.class_name
        for n in nodes:
            if isinstance(n, ast.Assign):
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        ctx.locals_.setdefault(t.id, []).append(n.value)
                        self._infer_type(ctx, t.id, n.value)
            elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
                if n.value is not None:
                    ctx.locals_.setdefault(n.target.id, []).append(n.value)
                    self._infer_type(ctx, n.target.id, n.value)
                t = self._ann_class(n.annotation)
                if t:
                    ctx.var_types[n.target.id] = t
            elif isinstance(n, (ast.For, ast.AsyncFor)) and isinstance(n.target, ast.Name):
                m = self._entity_of_chain(n.iter, ctx)
                if m is not None:
                    ctx.var_types[n.target.id] = m.class_name
            elif isinstance(n, ast.With):
                for item in n.items:
                    if isinstance(item.optional_vars, ast.Name):
                        pass
        return nodes

    def _infer_type(self, ctx: FuncCtx, var: str, val: ast.AST) -> None:
        if isinstance(val, ast.Call) and name_of(val.func) in self.class_index and not isinstance(val.func, ast.Attribute):
            ctx.var_types[var] = name_of(val.func)  # type: ignore[assignment]
            return
        if isinstance(val, ast.Call) and isinstance(val.func, ast.Attribute) and name_of(val.func) in self.class_index and \
                name_of(val.func) in self.model_by_class:
            ctx.var_types[var] = name_of(val.func)  # type: ignore[assignment]
            return
        if isinstance(val, ast.Await):
            val = val.value
        if isinstance(val, ast.Call) and isinstance(val.func, ast.Attribute) and val.func.attr not in GENERIC_METHOD_NAMES:
            rets = {self._return_class(fid) for fid in self.methods_by_name.get(val.func.attr, [])}
            if len(rets) == 1 and None not in rets:
                ctx.var_types[var] = next(iter(rets))  # type: ignore[assignment]
                return
        term = call_name(val)
        m = self._entity_of_chain(val, ctx)
        if m is not None:
            if term in SINGLE_TERMINALS:
                ctx.var_types[var] = m.class_name
            elif term in LIST_TERMINALS:
                ctx.list_types[var] = m.class_name

    def _return_class(self, fid: str) -> str | None:
        c = self.funcs.get(fid)
        node = c.node if c else None
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            r = self._ann_class(node.returns)
            return r if r in self.model_by_class else None
        return None

    # ----- ORM entity helpers
    def _model_of(self, node: ast.AST | None) -> ModelDef | None:
        if isinstance(node, ast.Name):
            return self.model_by_class.get(node.id)
        if isinstance(node, ast.Attribute):
            return self.model_by_class.get(node.attr)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return self.model_by_class.get(node.value)
        return None

    def _entity_of_chain(self, node: ast.AST, ctx: FuncCtx, _active: frozenset[str] = frozenset()) -> ModelDef | None:
        """Find the model a query chain operates on: select(User)..., session.query(User)..., session.get(User, 1).

        ``_active`` holds the variable names currently being resolved, so a statement
        assigned from itself (``q = q.where(...)``) cannot recurse forever (debt D14).
        """
        cur: ast.AST | None = node
        found: ModelDef | None = None
        while cur is not None:
            if isinstance(cur, ast.Await):
                cur = cur.value
                continue
            if isinstance(cur, ast.Call):
                nm = call_name(cur)
                if nm in STATEMENT_BUILDERS or nm in ("get", "get_one", "scalar_one", "execute", "scalars", "first", "all"):
                    for a in cur.args:
                        m = self._model_of(a) if not isinstance(a, ast.Constant) else None
                        if m is None and isinstance(a, ast.Attribute):
                            m = self._model_of(a.value)  # select(User.email) -> User
                        if m is None and isinstance(a, ast.Call):
                            m = self._entity_of_chain(a, ctx, _active)
                        if m is not None:
                            found = m
                if isinstance(cur.func, ast.Attribute):
                    cur = cur.func.value
                    continue
                if isinstance(cur.func, ast.Name) and cur.func.id in self.model_by_class and call_name(cur) not in STATEMENT_BUILDERS:
                    return self.model_by_class[cur.func.id]
                break
            if isinstance(cur, ast.Attribute):
                cur = cur.value
                continue
            if isinstance(cur, ast.Name) and cur.id in ctx.locals_ and cur.id not in _active:  # statement built in a variable earlier
                inner = _active | {cur.id}
                for v in ctx.locals_[cur.id][:2]:
                    m = self._entity_of_chain(v, ctx, inner)
                    if m is not None:
                        return m
            break
        return found

    # ----- dependency creation
    def _add(self, ctx: FuncCtx, line: int, **kw_: object) -> None:
        dep = CodeDependency(file=ctx.unit.rel, function=ctx.qualname if ctx.qualname != "<module>" else "<module>",
                             function_id=ctx.function_id, line=line, **kw_)  # type: ignore[arg-type]
        dep.finalize()
        prev = self._deps.get(dep.dep_id)
        if prev is None:
            self._deps[dep.dep_id] = dep
        else:
            for c, roles in dep.column_roles.items():
                prev.column_roles.setdefault(c, [])
                for r in roles:
                    if r not in prev.column_roles[c]:
                        prev.column_roles[c].append(r)

    def _sql_dependencies(self, ctx: FuncCtx, node: ast.AST, cands: list[Resolved], source: str, *, from_exec: bool) -> None:
        any_ok = False
        for c in cands:
            if not c.text.strip():
                continue
            shown = _segment(ctx.unit, node, 400) if c.dynamic else " ".join(c.text.split())[:400]
            a = analyze_sql(c.text, self.schema)
            if a.error or not a.kinds:
                if from_exec:
                    self._add(ctx, node.lineno, operation="UNKNOWN", columns=[], query_source="DYNAMIC_SQL" if c.dynamic else source,  # type: ignore[arg-type]
                              confidence="UNRESOLVED", resolution="UNRESOLVED", snippet=shown[:300],
                              notes=[f"SQL could not be parsed: {a.error or 'unrecognised statement'}"])
                    any_ok = True
                continue
            any_ok = True
            for r in a.refs:
                if r.table.startswith("__dyn"):
                    self._add(ctx, node.lineno, operation=r.operation, columns=[], query_source="DYNAMIC_SQL",  # type: ignore[arg-type]
                              confidence="UNRESOLVED", resolution="UNRESOLVED", snippet=shown[:300],
                              notes=["table name is dynamic"])
                    continue
                cols = sorted(k for k in r.columns if not k.startswith("__dyn"))
                notes = list(dict.fromkeys(r.notes))
                if c.def_line and c.def_line != node.lineno:
                    notes.append(f"SQL text defined at line {c.def_line}")
                if c.dynamic:
                    notes.append("SQL text is built dynamically; only its static parts were analysed")
                conf = "DIRECT" if not (c.dynamic or r.ambiguous) else "INFERRED"
                self._add(ctx, node.lineno, operation=r.operation, table=r.table, schema_name=r.schema, columns=cols,  # type: ignore[arg-type]
                          column_roles={k: sorted(v) for k, v in r.columns.items() if not k.startswith("__dyn")},
                          query_source=source, confidence=conf, resolution="PARTIAL" if c.dynamic else "RESOLVED",  # type: ignore[arg-type]
                          snippet=shown, star=r.star, notes=notes,
                          sql=None if c.dynamic else c.text.strip(), param_style=a.param_style)
        for c in cands:
            for n in c.nodes:
                self.processed_consts.add(id(n))
        if from_exec and not any_ok:
            pass

    def _analyze_function(self, ctx: FuncCtx) -> None:
        nodes = self._prepare(ctx)
        handled_calls: set[int] = set()
        for n in nodes:
            if isinstance(n, ast.Call):
                self._visit_call(ctx, n, handled_calls)
            elif isinstance(n, ast.Attribute):
                self._visit_attribute(ctx, n)
        # call graph raw calls
        for n in nodes:
            if isinstance(n, ast.Call):
                f = n.func
                if isinstance(f, ast.Name):
                    ctx.calls.append(("name", None, f.id, n.lineno))
                elif isinstance(f, ast.Attribute):
                    v = f.value
                    if isinstance(v, ast.Name):
                        ctx.calls.append(("attr", v.id, f.attr, n.lineno))
                    elif isinstance(v, ast.Attribute) and isinstance(v.value, ast.Name) and v.value.id == "self":
                        ctx.calls.append(("selfattr", v.attr, f.attr, n.lineno))
                    else:
                        ctx.calls.append(("attr", None, f.attr, n.lineno))

    # ----- calls
    def _visit_call(self, ctx: FuncCtx, call: ast.Call, handled: set[int]) -> None:
        nm = call_name(call)
        if id(call) in handled:
            return
        # raw SQL: text(...) and execute-like calls
        if nm == "text" and call.args:
            cands = self.resolve(call.args[0], ctx, ctx.unit)
            if cands:
                self._sql_dependencies(ctx, call, cands, "SQLALCHEMY_TEXT", from_exec=True)
            else:
                self._unresolved_sql(ctx, call, call.args[0], "text() argument is not statically resolvable")
            return
        if nm in EXEC_METHODS and isinstance(call.func, ast.Attribute) and call.args:
            arg = call.args[0]
            if call_name(arg) == "text":
                return  # handled by the text() call itself
            if self._is_orm_statement(arg, ctx):
                return
            cands = self.resolve(arg, ctx, ctx.unit)
            if cands:
                self._sql_dependencies(ctx, call, cands, "RAW_SQL", from_exec=True)
                return
            recv = name_of(call.func.value) or ""
            stringish = isinstance(arg, (ast.JoinedStr, ast.BinOp)) or (call_name(arg) in ("format", "join"))
            if stringish or (any(k in recv.lower() for k in DB_LIKE_RECEIVERS) and isinstance(arg, (ast.Name, ast.Attribute, ast.Call))):
                self._unresolved_sql(ctx, call, arg, "SQL passed to execute is not statically resolvable")
            return
        # ORM entity usage
        self._orm_call(ctx, call, nm)

    def _unresolved_sql(self, ctx: FuncCtx, node: ast.AST, arg: ast.AST, why: str) -> None:
        self._add(ctx, node.lineno, operation="UNKNOWN", columns=[], query_source="DYNAMIC_SQL", confidence="UNRESOLVED",
                  resolution="UNRESOLVED", snippet=_segment(ctx.unit, arg), notes=[why])

    def _is_orm_statement(self, arg: ast.AST, ctx: FuncCtx) -> bool:
        if isinstance(arg, ast.Name) and arg.id in ctx.locals_:
            return any(self._is_orm_statement(v, ctx) for v in ctx.locals_[arg.id][:2])
        cur = arg
        while isinstance(cur, (ast.Call, ast.Attribute)):
            if isinstance(cur, ast.Call):
                if call_name(cur) in STATEMENT_BUILDERS and isinstance(cur.func, ast.Name):
                    return True
                cur = cur.func
            else:
                cur = cur.value
        return False

    def _statement_op(self, node: ast.AST, ctx: FuncCtx) -> str:
        top = node
        while True:
            p = ctx.parents.get(id(top))
            if isinstance(p, (ast.Call, ast.Attribute, ast.keyword, ast.Compare, ast.BoolOp, ast.UnaryOp, ast.BinOp, ast.Tuple,
                              ast.List, ast.Starred, ast.Subscript, ast.Await, ast.Dict, ast.Set)):
                top = p
            else:
                break
        names = {call_name(n) for n in ast.walk(top) if isinstance(n, ast.Call)}
        if "delete" in names:
            return "DELETE"
        if "update" in names:
            return "UPDATE"
        if names & {"insert", "add", "add_all", "bulk_insert_mappings", "bulk_save_objects"}:
            return "INSERT"
        return "SELECT"

    def _role(self, node: ast.AST, ctx: FuncCtx) -> str:
        cur = node
        while True:
            p = ctx.parents.get(id(cur))
            if p is None:
                return "reference"
            if isinstance(p, ast.Call):
                nm = call_name(p)
                if nm in ("where", "filter", "having", "filter_by", "exists", "any", "has"):
                    return "where"
                if nm in ("order_by", "asc", "desc"):
                    return "order"
                if nm == "group_by":
                    return "group"
                if nm in ("join", "outerjoin", "on"):
                    return "join"
                if nm in ("values", "set", "update"):
                    return "set"
                if nm in ("select", "query", "load_only", "with_entities", "options", "add_columns", "column"):
                    return "select"
            cur = p

    def _orm_call(self, ctx: FuncCtx, call: ast.Call, nm: str | None) -> None:
        line = call.lineno
        # constructors: User(email=..., ...)
        m = None
        if isinstance(call.func, ast.Name) and call.func.id in self.model_by_class:
            m = self.model_by_class[call.func.id]
        elif isinstance(call.func, ast.Attribute) and call.func.attr in self.model_by_class and \
                isinstance(call.func.value, ast.Name) and call.func.value.id not in ("self", "cls"):
            m = self.model_by_class[call.func.attr]
        if m is not None and m.table:
            cols, extra = [], []
            for k in call.keywords:
                if k.arg is None:
                    extra.append("**kwargs expansion")
                    continue
                mc = m.column_by_attr(k.arg)
                if mc is not None:
                    cols.append(mc.column)
            self._add(ctx, line, operation="INSERT", table=m.table, schema_name=m.schema_name, columns=sorted(cols),
                      column_roles={c: ["insert"] for c in cols}, query_source="ORM_QUERY", confidence="DIRECT",
                      resolution="PARTIAL" if extra else "RESOLVED", snippet=_segment(ctx.unit, call), model_class=m.class_name,
                      notes=["model constructor (instance creation)"] + extra)
            return
        # entity passed to query builders / session methods
        if nm in ("query", "select", "update", "delete", "insert", "get", "get_one", "join", "outerjoin", "merge", "refresh", "add_columns",
                  "with_entities") and call.args:
            for a in call.args:
                ent = self._model_of(a) if isinstance(a, (ast.Name, ast.Attribute)) and not isinstance(a, ast.Constant) else None
                if ent is None and isinstance(a, ast.Attribute):
                    continue
                if isinstance(a, ast.Attribute) and ent is not None and a.attr not in self.model_by_class:
                    continue
                if ent is not None and ent.table:
                    op = self._statement_op(call, ctx)
                    whole = nm in ("query", "select", "get", "get_one", "join", "outerjoin", "refresh")
                    if nm == "update":
                        op = "UPDATE"
                    elif nm == "delete":
                        op = "DELETE"
                    elif nm == "insert":
                        op = "INSERT"
                    self._add(ctx, line, operation=op, table=ent.table, schema_name=ent.schema_name,  # type: ignore[arg-type]
                              columns=["*"] if whole and op == "SELECT" else [], column_roles={"*": ["select"]} if whole and op == "SELECT" else {},
                              query_source="ORM_QUERY", confidence="DIRECT", resolution="RESOLVED", snippet=_segment(ctx.unit, call),
                              star=whole and op == "SELECT", model_class=ent.class_name,
                              notes=["loads every mapped column of the model"] if whole and op == "SELECT" else [])
        # filter_by / values / update({...}) on a chain
        if nm in ("filter_by", "values", "update", "set", "where_by") and isinstance(call.func, ast.Attribute):
            ent = self._entity_of_chain(call.func.value, ctx)
            if ent is not None and ent.table:
                role = "where" if nm in ("filter_by", "where_by") else "set"
                names = [k.arg for k in call.keywords if k.arg]
                for a in call.args:
                    if isinstance(a, ast.Dict):
                        names += [k.value for k in a.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]
                cols = []
                for n_ in names:
                    mc = ent.column_by_attr(n_) or ent.column_by_name(n_)
                    if mc is not None:
                        cols.append(mc.column)
                if cols:
                    op = self._statement_op(call, ctx)
                    self._add(ctx, line, operation=op, table=ent.table, schema_name=ent.schema_name,  # type: ignore[arg-type]
                              columns=sorted(set(cols)), column_roles={c: [role] for c in cols}, query_source="ORM_QUERY",
                              confidence="DIRECT", resolution="RESOLVED", snippet=_segment(ctx.unit, call), model_class=ent.class_name)
        if nm == "getattr" and len(call.args) >= 2 and isinstance(call.args[1], ast.Constant) and isinstance(call.args[1].value, str):
            ent = self._model_of(call.args[0])
            if ent is not None and ent.table:
                mc = ent.column_by_attr(call.args[1].value)
                if mc is not None:
                    self._add(ctx, line, operation=self._statement_op(call, ctx), table=ent.table, schema_name=ent.schema_name,  # type: ignore[arg-type]
                              columns=[mc.column], column_roles={mc.column: ["reference"]}, query_source="ORM_ATTRIBUTE", confidence="DIRECT",
                              resolution="RESOLVED", snippet=_segment(ctx.unit, call), model_class=ent.class_name)

    # ----- attribute access
    def _visit_attribute(self, ctx: FuncCtx, node: ast.Attribute) -> None:
        v = node.value
        # Core: users.c.email
        if isinstance(v, ast.Attribute) and v.attr == "c" and isinstance(v.value, ast.Name) and v.value.id in self.core_by_var:
            md = self.core_by_var[v.value.id]
            mc = md.column_by_name(node.attr)
            if md.table and mc:
                self._add(ctx, node.lineno, operation=self._statement_op(node, ctx), table=md.table, schema_name=md.schema_name,  # type: ignore[arg-type]
                          columns=[mc.column], column_roles={mc.column: [self._role(node, ctx)]}, query_source="CORE_TABLE",
                          confidence="DIRECT", resolution="RESOLVED", snippet=_segment(ctx.unit, node), model_class=md.class_name)
            return
        ent = self._model_of(v) if isinstance(v, (ast.Name, ast.Attribute)) else None
        direct = ent is not None
        if ent is None and isinstance(v, ast.Name):
            cls = ctx.var_types.get(v.id)
            ent = self.model_by_class.get(cls) if cls else None
        if ent is None or not ent.table or ent.kind != "DECLARATIVE":
            return
        mc = ent.column_by_attr(node.attr)
        if mc is None:
            return
        if isinstance(v, ast.Name) and direct and v.id in ctx.var_types and v.id not in self.model_by_class:
            direct = False
        role = self._role(node, ctx)
        self._add(ctx, node.lineno, operation=self._statement_op(node, ctx), table=ent.table, schema_name=ent.schema_name,  # type: ignore[arg-type]
                  columns=[mc.column], column_roles={mc.column: [role]}, query_source="ORM_ATTRIBUTE",
                  confidence="DIRECT" if direct else "INFERRED", resolution="RESOLVED", snippet=_segment(ctx.unit, node),
                  model_class=ent.class_name,
                  notes=[] if direct else [f"instance attribute access; '{v.id}' inferred to be {ent.class_name}"])  # type: ignore[union-attr]

    # ----------------------------------------------------------------- standalone SQL strings
    def _standalone_strings(self, u: Unit) -> None:
        ctxs = {c.qualname: c for c in self.funcs.values() if c.unit is u}

        def owner(node: ast.AST) -> FuncCtx:
            best = ctxs["<module>"]
            for c in ctxs.values():
                if c.node is not None and c.line <= node.lineno <= c.end_line and c.line >= best.line:
                    best = c
            return best

        docstrings: set[int] = set()
        for n in ast.walk(u.tree):
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body and \
                    isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant):
                docstrings.add(id(n.body[0].value))
        for n in ast.walk(u.tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in self.processed_consts and id(n) not in docstrings:
                if len(n.value) > 20_000 or not looks_like_sql(n.value):
                    continue
                a = analyze_sql(n.value, self.schema)
                if a.error or not a.kinds or not a.refs:
                    continue
                ctx = owner(n)
                self._sql_dependencies(ctx, n, [Resolved(n.value, False, [n], n.lineno)], "RAW_SQL", from_exec=False)
                for d in list(self._deps.values()):
                    if d.file == u.rel and d.line == n.lineno and d.query_source == "RAW_SQL" and d.confidence == "DIRECT" \
                            and "standalone SQL string" not in " ".join(d.notes):
                        d.confidence = "INFERRED"
                        d.notes.append("standalone SQL string (not seen passed to a recognised execute call)")

    # ----------------------------------------------------------------- model definition dependencies
    def _model_dependencies(self) -> None:
        for md in self.models:
            if not md.table:
                self._add_def(md, md.line, operation="MODEL_DEFINITION", table=None, columns=[], conf="UNRESOLVED",
                              res="UNRESOLVED", note="; ".join(md.notes) or "model could not be resolved")
                continue
            self._add_def(md, md.line, operation="MODEL_DEFINITION", table=md.table, columns=[], conf="DIRECT", res="RESOLVED",
                          note=f"{md.kind.lower().replace('_', ' ')} mapped to table '{md.table}'")
            for c in md.columns:
                self._add_def(md, c.line, operation="MODEL_DEFINITION", table=md.table, columns=[c.column], conf="DIRECT",
                              res="RESOLVED" if c.resolved else "PARTIAL", note=f"{md.class_name}.{c.attr} declares column '{c.column}'",
                              schema=md.schema_name)
                if c.foreign_key and "." in c.foreign_key:
                    t, _, col = c.foreign_key.rpartition(".")
                    self._add_def(md, c.line, operation="FOREIGN_KEY", table=t.split(".")[-1], columns=[col], conf="DIRECT", res="RESOLVED",
                                  note=f"{md.class_name}.{c.attr} references {c.foreign_key}")
            for ix in md.indexes:
                for col in ix["columns"]:
                    self._add_def(md, ix["line"], operation="MODEL_DEFINITION", table=md.table, columns=[col], conf="DIRECT", res="RESOLVED",
                                  note=f"index {ix['name'] or ''} declared in {md.class_name}.__table_args__", schema=md.schema_name)
            for k in md.constraints:
                for col in k.get("columns", []):
                    self._add_def(md, k["line"], operation="MODEL_DEFINITION", table=md.table, columns=[col], conf="DIRECT", res="RESOLVED",
                                  note=f"{k['kind']} constraint declared in {md.class_name}.__table_args__", schema=md.schema_name)

    def _add_def(self, md: ModelDef, line: int, *, operation: str, table: str | None, columns: list[str], conf: str, res: str, note: str,
                 schema: str | None = None) -> None:
        u = next((x for x in self.units if x.rel == md.file), None)
        snippet = u.lines[line - 1].strip()[:200] if u and 0 < line <= len(u.lines) else ""
        dep = CodeDependency(file=md.file, function=md.class_name, function_id=f"{md.file}::{md.class_name}", line=line,
                             operation=operation, table=table, schema_name=schema or md.schema_name, columns=columns,  # type: ignore[arg-type]
                             column_roles={c: ["definition"] for c in columns}, query_source="ORM_MODEL" if md.kind == "DECLARATIVE" else "CORE_TABLE",
                             confidence=conf, resolution=res, snippet=snippet, model_class=md.class_name, notes=[note])  # type: ignore[arg-type]
        dep.finalize()
        self._deps.setdefault(dep.dep_id, dep)

    # ----------------------------------------------------------------- call graph
    def _call_graph(self) -> None:
        by_class_method: dict[tuple[str, str], str] = {}
        for fid, c in self.funcs.items():
            if c.class_name and c.node is not None and not isinstance(c.node, ast.ClassDef) and c.qualname.count(".") >= 1:
                parts = c.qualname.split(".")
                if len(parts) >= 2 and parts[-2] == c.class_name:
                    by_class_method[(c.class_name, parts[-1])] = fid
        module_funcs: dict[tuple[str, str], str] = {}
        for fid, c in self.funcs.items():
            if c.node is not None and not isinstance(c.node, ast.ClassDef) and "." not in c.qualname:
                module_funcs[(c.unit.rel, c.qualname)] = fid
        unique_name: dict[str, str] = {}
        for nm, fids in self.methods_by_name.items():
            if len(fids) == 1 and nm not in GENERIC_METHOD_NAMES and not nm.startswith("__"):
                unique_name[nm] = fids[0]
        edges: dict[tuple[str, str], CallEdge] = {}
        for fid, c in self.funcs.items():
            for kind, owner, name, line in c.calls:
                target, how = None, None
                if kind == "name":
                    target = module_funcs.get((c.unit.rel, name))
                    how = "UNIQUE_NAME"
                    if target is None and name in self.class_index and (name, "__init__") in by_class_method:
                        target, how = by_class_method[(name, "__init__")], "UNIQUE_NAME"
                    if target is None and name in unique_name and name not in GENERIC_METHOD_NAMES:
                        target = unique_name[name]
                elif kind == "attr" and owner == "self" and c.class_name:
                    target, how = by_class_method.get((c.class_name, name)), "SELF_METHOD"
                elif kind == "selfattr" and c.class_name:
                    typ = self.class_attr_types.get(c.class_name, {}).get(owner or "")
                    if typ:
                        target, how = by_class_method.get((typ, name)), "CLASS_ATTRIBUTE_TYPE"
                elif kind == "attr" and owner:
                    typ = c.var_types.get(owner) or (owner if owner in self.class_index else None)
                    if typ:
                        target, how = by_class_method.get((typ, name)), "CLASS_ATTRIBUTE_TYPE"
                if target is None and kind in ("attr", "selfattr") and name in unique_name and owner not in ("self",):
                    target, how = unique_name[name], "UNIQUE_NAME"
                if target and target != fid:
                    edges.setdefault((fid, target), CallEdge(caller=fid, callee=target, line=line, resolution=how))  # type: ignore[arg-type]
        self.result.call_edges = list(edges.values())


def analyze_repository(scan: ScanResult, schema: SchemaModel | None = None) -> RepoAnalysis:
    return PythonRepoAnalyzer(scan, schema).run()
