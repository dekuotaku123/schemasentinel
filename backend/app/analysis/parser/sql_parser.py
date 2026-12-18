"""SQLGlot based PostgreSQL migration parser.

Responsibilities
* split a migration file into statements while keeping source locations,
* parse each statement with SQLGlot (``postgres`` dialect),
* normalize it into :class:`SchemaOperation` records,
* explicitly classify anything it does not understand (never guess).

SQLGlot falls back to a generic ``Command`` node for syntax it cannot parse
(e.g. ``ALTER TYPE .. ADD VALUE``).  A few such forms are recognised by a small,
explicit matcher and reported with ``support="PARTIAL"``; everything else is
reported as ``UNSUPPORTED``.  Parsing is *not* a security boundary: see
``app.sandbox.policy`` for the execution safety policy.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.dialects.postgres import Postgres
from sqlglot.errors import ParseError, SqlglotError, TokenError

from app.analysis.parser.operations import (
    OpType,
    ParsedMigration,
    ParsedStatement,
    SchemaOperation,
    SupportLevel,
)
from app.analysis.parser.types import canonical_type, is_serial
from app.analysis.schema.model import (
    DEFAULT_SCHEMA,
    ColumnModel,
    ConstraintModel,
    IndexModel,
    TableModel,
    auto_constraint_name,
    auto_index_name,
    normalize_expr,
    qname,
)

logging.getLogger("sqlglot").setLevel(logging.ERROR)

DIALECT = "postgres"
MAX_STATEMENT_CHARS = 2_000_000


# ----------------------------------------------------------------------------
# statement splitting
# ----------------------------------------------------------------------------
@dataclass
class RawStatement:
    text: str
    start: int
    end: int  # exclusive
    line_start: int
    line_end: int
    comments: list[str] = field(default_factory=list)


def _only_fills_nulls(update: exp.Update, written: list[str]) -> bool:
    """True when the WHERE clause is `a IS NULL [AND b IS NULL ...]` and every written column is among those: such an UPDATE can only
    write into cells that are currently NULL, so it overwrites no existing value. Anything else (OR, other predicates, NOT NULL) is False."""
    where = update.args.get("where")
    if where is None or not written:
        return False
    nulls: set[str] = set()

    def walk(node: exp.Expression) -> bool:
        while isinstance(node, exp.Paren):
            node = node.this
        if isinstance(node, exp.And):
            return walk(node.this) and walk(node.expression)
        if isinstance(node, exp.Is) and not node.args.get("negate") and isinstance(node.expression, exp.Null) and isinstance(node.this, exp.Column):
            nulls.add(_ident(node.this))
            return True
        return False

    return walk(where.this) and set(written) <= nulls


def _line_of(sql: str, offset: int) -> int:
    return sql.count("\n", 0, offset) + 1


def split_statements(sql: str) -> tuple[list[RawStatement], str | None]:
    """Split on top-level semicolons using SQLGlot's tokenizer (quote/dollar-quote aware)."""
    try:
        tokens = Postgres().tokenize(sql)
    except (TokenError, SqlglotError) as ex:  # unterminated quote etc.
        return _fallback_split(sql), f"tokenizer error: {str(ex).splitlines()[0][:200]}"
    out: list[RawStatement] = []
    cur: list = []
    comments: list[str] = []

    def flush() -> None:
        nonlocal cur, comments
        if cur:
            first, last = cur[0], cur[-1]
            start, end = first.start, last.end + 1
            out.append(RawStatement(sql[start:end], start, end, _line_of(sql, start), _line_of(sql, end - 1),
                                    [c.strip() for c in comments if c and c.strip()]))
        cur, comments = [], []

    for tok in tokens:
        if tok.token_type.name == "SEMICOLON":
            comments.extend(tok.comments or [])
            flush()
            continue
        cur.append(tok)
        comments.extend(tok.comments or [])
    flush()
    return out, None


def _fallback_split(sql: str) -> list[RawStatement]:
    """Very conservative fallback used only when tokenization fails: one statement per blank-line block."""
    out: list[RawStatement] = []
    pos = 0
    for block in re.split(r"\n\s*\n", sql):
        idx = sql.find(block, pos)
        if idx < 0:
            continue
        pos = idx + len(block)
        if block.strip():
            out.append(RawStatement(block.strip(), idx, pos, _line_of(sql, idx), _line_of(sql, pos - 1)))
    return out


# ----------------------------------------------------------------------------
# identifier helpers
# ----------------------------------------------------------------------------
def _ident(node) -> str:
    """Return a PostgreSQL-folded identifier (unquoted => lower case)."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node.lower()
    if isinstance(node, exp.Column):
        node = node.this
    if isinstance(node, exp.Identifier):
        return node.name if node.args.get("quoted") else node.name.lower()
    name = getattr(node, "name", None)
    return (name or node.sql(DIALECT)).lower()


def _table_ref(t: exp.Table) -> tuple[str, str]:
    schema = _ident(t.args.get("db")) if t.args.get("db") is not None else DEFAULT_SCHEMA
    return schema or DEFAULT_SCHEMA, _ident(t.this)


def _expr_sql(node) -> str:
    return node.sql(DIALECT) if node is not None else ""


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.DOTALL)
    text = re.sub(r"--[^\n]*", " ", text)
    return re.sub(r"\s+", " ", text).strip()


# ----------------------------------------------------------------------------
# column / constraint builders
# ----------------------------------------------------------------------------
_REF_OPT = re.compile(r"ON\s+(DELETE|UPDATE)\s+(CASCADE|SET NULL|SET DEFAULT|RESTRICT|NO ACTION)", re.IGNORECASE)


def _ref_actions(ref: exp.Reference) -> tuple[str | None, str | None, bool]:
    on_delete = on_update = None
    deferrable = False
    for opt in ref.args.get("options") or []:
        s = opt if isinstance(opt, str) else _expr_sql(opt)
        m = _REF_OPT.search(s)
        if m:
            if m.group(1).upper() == "DELETE":
                on_delete = m.group(2).upper()
            else:
                on_update = m.group(2).upper()
        if "DEFERRABLE" in s.upper() and "NOT" not in s.upper():
            deferrable = True
    return on_delete, on_update, deferrable


def _ref_target(ref: exp.Reference) -> tuple[str | None, str | None, list[str]]:
    target = ref.this
    cols: list[str] = []
    table = None
    if isinstance(target, exp.Schema):
        table = target.this
        cols = [_ident(c) for c in target.expressions]
    elif isinstance(target, exp.Table):
        table = target
    if isinstance(table, exp.Table):
        s, n = _table_ref(table)
        return s, n, cols
    return None, None, cols


def _fk_constraint(cols: list[str], ref: exp.Reference, name: str | None) -> ConstraintModel:
    rs, rt, rcols = _ref_target(ref)
    od, ou, deferrable = _ref_actions(ref)
    return ConstraintModel(name=name, kind="FOREIGN KEY", columns=cols, ref_schema=rs, ref_table=rt,
                           ref_columns=rcols, on_delete=od, on_update=ou, deferrable=deferrable)


def _check_columns(expr: exp.Expression) -> list[str]:
    seen: dict[str, None] = {}
    for c in expr.find_all(exp.Column):
        seen.setdefault(_ident(c.this), None)
    return list(seen)


def build_column(cd: exp.ColumnDef, table_name: str) -> tuple[ColumnModel, list[ConstraintModel], list[str]]:
    """Return (column, column-level constraints, notes)."""
    notes: list[str] = []
    name = _ident(cd.this)
    kind = cd.args.get("kind")
    if isinstance(kind, exp.DataType):
        dtype = canonical_type(kind)
        serial = is_serial(kind)
    else:
        dtype, serial = "unknown", False
        notes.append(f"column {name}: type not understood")
    col = ColumnModel(name=name, data_type=dtype, nullable=True, serial=serial)
    if serial:
        col.nullable = False
        col.default = f"nextval('{table_name}_{name}_seq'::regclass)"
    cons: list[ConstraintModel] = []
    for c in cd.args.get("constraints") or []:
        k = c.args.get("kind") if isinstance(c, exp.ColumnConstraint) else c
        cname = _ident(c.this) if isinstance(c, exp.ColumnConstraint) and c.this is not None else None
        if isinstance(k, exp.NotNullColumnConstraint):
            col.nullable = bool(k.args.get("allow_null"))
        elif isinstance(k, exp.PrimaryKeyColumnConstraint):
            col.nullable = False
            cons.append(ConstraintModel(name=cname, kind="PRIMARY KEY", columns=[name]))
        elif isinstance(k, exp.UniqueColumnConstraint):
            cons.append(ConstraintModel(name=cname, kind="UNIQUE", columns=[name]))
        elif isinstance(k, exp.DefaultColumnConstraint):
            col.default = _expr_sql(k.this)
        elif isinstance(k, exp.Reference):
            cons.append(_fk_constraint([name], k, cname))
        elif isinstance(k, exp.CheckColumnConstraint):
            cons.append(ConstraintModel(name=cname, kind="CHECK", columns=_check_columns(k.this) or [name],
                                        expression=normalize_expr(_expr_sql(k.this))))
        elif isinstance(k, exp.GeneratedAsIdentityColumnConstraint):
            col.identity = "ALWAYS" if k.this else "BY DEFAULT"
            col.nullable = False
        elif type(k).__name__ in ("ComputedColumnConstraint", "GeneratedAsRowColumnConstraint"):
            col.generated_expr = _expr_sql(k.this) if k.this is not None else _expr_sql(k)
        elif type(k).__name__ in ("CollateColumnConstraint", "CommentColumnConstraint"):
            pass
        else:
            notes.append(f"column {name}: constraint {type(k).__name__} not modeled")
    for cn in cons:
        if cn.name is None:
            cn.name = auto_constraint_name(table_name, cn.kind, cn.columns)
            cn.name_inferred = True
    return col, cons, notes


def _table_constraint(node, table_name: str) -> ConstraintModel | None:
    name = None
    inner = node
    if isinstance(node, exp.Constraint):
        name = _ident(node.this) if node.this is not None else None
        inner = next((e for e in node.expressions if e is not None), None)
    cm: ConstraintModel | None = None
    if isinstance(inner, exp.PrimaryKey):
        cm = ConstraintModel(name=name, kind="PRIMARY KEY", columns=[_ident(c) for c in inner.expressions])
    elif isinstance(inner, exp.ForeignKey):
        ref = inner.args.get("reference")
        if isinstance(ref, exp.Reference):
            cm = _fk_constraint([_ident(c) for c in inner.expressions], ref, name)
    elif isinstance(inner, exp.UniqueColumnConstraint):
        sch = inner.this
        cols = [_ident(c) for c in sch.expressions] if isinstance(sch, exp.Schema) else []
        cm = ConstraintModel(name=name, kind="UNIQUE", columns=cols)
    elif isinstance(inner, exp.CheckColumnConstraint):
        cm = ConstraintModel(name=name, kind="CHECK", columns=_check_columns(inner.this),
                             expression=normalize_expr(_expr_sql(inner.this)))
    if cm is not None and cm.name is None:
        cm.name = auto_constraint_name(table_name, cm.kind, cm.columns)
        cm.name_inferred = True
    return cm


def build_table_def(create: exp.Create) -> tuple[TableModel | None, list[str], SupportLevel]:
    notes: list[str] = []
    schema_node = create.this
    support: SupportLevel = "SUPPORTED"
    if isinstance(schema_node, exp.Schema):
        tbl = schema_node.this
        elems = schema_node.expressions
    elif isinstance(schema_node, exp.Table):
        tbl, elems = schema_node, []
    else:
        return None, ["CREATE TABLE target not understood"], "UNSUPPORTED"
    s, n = _table_ref(tbl)
    t = TableModel(schema_name=s, name=n)
    for el in elems:
        if isinstance(el, exp.ColumnDef):
            col, cons, nts = build_column(el, n)
            t.columns.append(col)
            t.constraints.extend(cons)
            notes.extend(nts)
        elif isinstance(el, exp.LikeProperty) or type(el).__name__ == "LikeProperty":
            notes.append("CREATE TABLE ... LIKE is not expanded")
            support = "PARTIAL"
        else:
            cm = _table_constraint(el, n)
            if cm is not None:
                t.constraints.append(cm)
            else:
                notes.append(f"table element {type(el).__name__} not modeled")
                support = "PARTIAL"
    # apply PK => NOT NULL
    pk = t.primary_key
    if pk:
        for c in pk.columns:
            col = t.column(c)
            if col:
                col.nullable = False
    props = create.args.get("properties")
    if props is not None:
        for p in props.expressions:
            pname = type(p).__name__
            if pname in ("TemporaryProperty", "UnloggedProperty"):
                notes.append("temporary/unlogged table")
                support = "PARTIAL"
            elif pname in ("PartitionedByProperty", "PartitionByRangeProperty", "InheritsProperty"):
                notes.append(f"{pname} not modeled")
                support = "PARTIAL"
    if isinstance(create.args.get("expression"), exp.Query):
        sel = create.args["expression"]
        support = "PARTIAL"
        notes.append("CREATE TABLE AS: column types unknown")
        for proj in getattr(sel, "expressions", []):
            if isinstance(proj, exp.Star):
                notes.append("CREATE TABLE AS SELECT *: columns not expanded")
                continue
            t.columns.append(ColumnModel(name=_ident(proj.alias_or_name), data_type="unknown"))
    return t, notes, support


# ----------------------------------------------------------------------------
# statement interpretation
# ----------------------------------------------------------------------------
@dataclass
class Interpretation:
    kind: str
    support: SupportLevel
    ops: list[SchemaOperation] = field(default_factory=list)
    tables: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    reason: str | None = None


def _qcol(schema: str, table: str, col: str) -> str:
    return f"{qname(schema, table)}.{col}"


def _index_from_create(e: exp.Create, table_name: str) -> tuple[IndexModel, str, str, bool, bool]:
    idx = e.this
    params = idx.args.get("params")
    cols: list[str] = []
    exprs: list[str] = []
    method = "btree"
    where = None
    if params is not None:
        if params.args.get("using") is not None:
            method = _expr_sql(params.args["using"]).lower()
        for k in params.args.get("columns") or []:
            inner = k.this if isinstance(k, exp.Ordered) else k
            if isinstance(inner, exp.Column):
                cols.append(_ident(inner.this))
                exprs.append(_ident(inner.this))
            else:
                exprs.append(_expr_sql(inner))
                # expression index: record referenced plain columns too (lower(email) -> email)
                for c in inner.find_all(exp.Column):
                    cols.append(_ident(c.this))
        if params.args.get("where") is not None:
            where = _expr_sql(params.args["where"].this)
    name_node = idx.this
    s, tn = _table_ref(idx.args["table"])
    inferred = name_node is None
    name = _ident(name_node) if name_node is not None else auto_index_name(tn, cols or exprs)
    im = IndexModel(name=name, columns=cols, expressions=exprs, unique=bool(e.args.get("unique")),
                    method=method, predicate=where, name_inferred=inferred)
    return im, s, tn, bool(e.args.get("concurrently")), bool(e.args.get("exists"))


_ENUM_ADD = re.compile(
    r"^ALTER TYPE (?P<name>[\w\".]+) ADD VALUE (?P<ine>IF NOT EXISTS )?'(?P<val>(?:[^']|'')*)'"
    r"(?: (?P<pos>BEFORE|AFTER) '(?P<ref>(?:[^']|'')*)')?$", re.IGNORECASE)
_ENUM_REN = re.compile(r"^ALTER TYPE (?P<name>[\w\".]+) RENAME VALUE '(?P<old>(?:[^']|'')*)' TO '(?P<new>(?:[^']|'')*)'$", re.IGNORECASE)
_VALIDATE = re.compile(r"^ALTER TABLE (?:ONLY )?(?P<name>[\w\".]+) VALIDATE CONSTRAINT (?P<c>[\w\"]+)$", re.IGNORECASE)
_OWNED_BY = re.compile(r"OWNED BY (?P<t>[\w\".]+)\.(?P<c>[\w\"]+)", re.IGNORECASE)


def _split_qualified(name: str) -> tuple[str, str]:
    parts = [p.strip('"') for p in name.split(".")]
    if len(parts) >= 2:
        return parts[-2].lower(), parts[-1]
    return DEFAULT_SCHEMA, parts[0].lower() if not name.startswith('"') else parts[0]


def _interpret_command(e: exp.Command, text: str) -> Interpretation:
    norm = _strip_comments(text).rstrip(";").strip()
    m = _ENUM_ADD.match(norm)
    if m:
        s, n = _split_qualified(m.group("name"))
        pos = (m.group("pos").upper(), m.group("ref").replace("''", "'")) if m.group("pos") else None
        op = SchemaOperation(op=OpType.ALTER_ENUM_ADD_VALUE, schema_name=s, enum_name=n,
                             enum_value=m.group("val").replace("''", "'"), enum_position=pos,
                             if_not_exists=bool(m.group("ine")))
        return Interpretation("ALTER_TYPE", "PARTIAL", [op], [], [],
                              "recognised by targeted matcher (SQLGlot returned a generic command)")
    m = _ENUM_REN.match(norm)
    if m:
        s, n = _split_qualified(m.group("name"))
        op = SchemaOperation(op=OpType.ALTER_ENUM_RENAME_VALUE, schema_name=s, enum_name=n,
                             enum_value=m.group("old").replace("''", "'"), new_name=m.group("new").replace("''", "'"))
        return Interpretation("ALTER_TYPE", "PARTIAL", [op], [], [],
                              "recognised by targeted matcher (SQLGlot returned a generic command)")
    m = _VALIDATE.match(norm)
    if m:
        s, n = _split_qualified(m.group("name"))
        op = SchemaOperation(op=OpType.VALIDATE_CONSTRAINT, schema_name=s, table=n,
                             constraint_name=m.group("c").strip('"').lower())
        return Interpretation("ALTER_TABLE", "PARTIAL", [op], [qname(s, n)], [],
                              "recognised by targeted matcher (SQLGlot returned a generic command)")
    head = " ".join(norm.split()[:3]).upper()
    return Interpretation(f"COMMAND:{head}", "UNSUPPORTED", [SchemaOperation(op=OpType.UNSUPPORTED, detail=head)],
                          [], [], f"statement type '{head}' is not modeled by SchemaSentinel's parser")


def _interpret_alter(e: exp.Alter, text: str) -> Interpretation:
    kind = str(e.args.get("kind") or "").upper()
    if kind == "INDEX":
        for a in e.args.get("actions") or []:
            if isinstance(a, exp.AlterRename):
                s, old = _table_ref(e.this)
                _, new = _table_ref(a.this)
                return Interpretation("ALTER_INDEX", "SUPPORTED",
                                      [SchemaOperation(op=OpType.RENAME_INDEX, schema_name=s, constraint_name=old, new_name=new)])
        return Interpretation("ALTER_INDEX", "UNSUPPORTED", [SchemaOperation(op=OpType.UNSUPPORTED, detail="ALTER INDEX action")],
                              reason="ALTER INDEX form not modeled")
    if kind != "TABLE":
        return Interpretation(f"ALTER_{kind or 'UNKNOWN'}", "UNSUPPORTED",
                              [SchemaOperation(op=OpType.UNSUPPORTED, detail=f"ALTER {kind}")],
                              reason=f"ALTER {kind} is not modeled")
    s, n = _table_ref(e.this)
    q = qname(s, n)
    ops: list[SchemaOperation] = []
    cols: list[str] = []
    unsupported: list[str] = []
    not_valid = bool(e.args.get("not_valid"))
    for a in e.args.get("actions") or []:
        if isinstance(a, exp.ColumnDef):
            col, cons, _ = build_column(a, n)
            ops.append(SchemaOperation(op=OpType.ADD_COLUMN, schema_name=s, table=n, column=col.name, column_def=col,
                                       if_not_exists=bool(a.args.get("exists"))))
            cols.append(_qcol(s, n, col.name))
            for cm in cons:
                ops.append(SchemaOperation(op=OpType.ADD_CONSTRAINT, schema_name=s, table=n, constraint=cm,
                                           column=col.name, not_valid=False, detail="column-level constraint of ADD COLUMN"))
        elif isinstance(a, exp.Drop):
            akind = str(a.args.get("kind") or "").upper()
            if akind == "COLUMN":
                target = a.args["tables"][0] if a.args.get("tables") else None
                col = _ident(target)
                ops.append(SchemaOperation(op=OpType.DROP_COLUMN, schema_name=s, table=n, column=col,
                                           if_exists=bool(a.args.get("exists")), cascade=bool(a.args.get("cascade"))))
                cols.append(_qcol(s, n, col))
            elif akind == "CONSTRAINT":
                target = a.args["tables"][0] if a.args.get("tables") else None
                ops.append(SchemaOperation(op=OpType.DROP_CONSTRAINT, schema_name=s, table=n,
                                           constraint_name=_ident(target.this if isinstance(target, exp.Table) else target),
                                           if_exists=bool(a.args.get("exists")), cascade=bool(a.args.get("cascade"))))
            else:
                unsupported.append(f"DROP {akind}")
        elif isinstance(a, exp.RenameColumn):
            old, new = _ident(a.this), _ident(a.args.get("to"))
            ops.append(SchemaOperation(op=OpType.RENAME_COLUMN, schema_name=s, table=n, column=old, new_name=new))
            cols.append(_qcol(s, n, old))
        elif isinstance(a, exp.AlterRename):
            _, new = _table_ref(a.this)
            ops.append(SchemaOperation(op=OpType.RENAME_TABLE, schema_name=s, table=n, new_name=new))
        elif isinstance(a, exp.AlterColumn):
            col = _ident(a.this)
            cols.append(_qcol(s, n, col))
            if a.args.get("dtype") is not None:
                dt = a.args["dtype"]
                ops.append(SchemaOperation(op=OpType.ALTER_COLUMN_TYPE, schema_name=s, table=n, column=col,
                                           new_type=canonical_type(dt),
                                           using=_expr_sql(a.args["using"]) if a.args.get("using") else None))
            elif a.args.get("allow_null") is not None and a.args.get("drop"):
                ops.append(SchemaOperation(op=OpType.DROP_NOT_NULL, schema_name=s, table=n, column=col))
            elif a.args.get("allow_null") is False:
                ops.append(SchemaOperation(op=OpType.SET_NOT_NULL, schema_name=s, table=n, column=col))
            elif a.args.get("allow_null") is True:
                ops.append(SchemaOperation(op=OpType.DROP_NOT_NULL, schema_name=s, table=n, column=col))
            elif a.args.get("default") is not None:
                ops.append(SchemaOperation(op=OpType.SET_DEFAULT, schema_name=s, table=n, column=col,
                                           default=_expr_sql(a.args["default"])))
            elif a.args.get("drop"):
                ops.append(SchemaOperation(op=OpType.DROP_DEFAULT, schema_name=s, table=n, column=col))
            else:
                unsupported.append(f"ALTER COLUMN {col} (unrecognised action)")
        elif isinstance(a, exp.AddConstraint):
            for c in a.expressions:
                cm = _table_constraint(c, n)
                if cm is None:
                    unsupported.append(f"ADD {type(c).__name__}")
                    continue
                ops.append(SchemaOperation(op=OpType.ADD_CONSTRAINT, schema_name=s, table=n, constraint=cm,
                                           not_valid=not_valid))
                if not_valid:
                    cm.validated = False
        else:
            unsupported.append(type(a).__name__)
    for u in unsupported:
        ops.append(SchemaOperation(op=OpType.UNSUPPORTED, schema_name=s, table=n, detail=f"ALTER TABLE action: {u}"))
    if not ops:
        return Interpretation("ALTER_TABLE", "UNSUPPORTED", [SchemaOperation(op=OpType.UNSUPPORTED, detail="ALTER TABLE")],
                              [q], cols, "no recognised ALTER TABLE action")
    support: SupportLevel = "PARTIAL" if unsupported else "SUPPORTED"
    return Interpretation("ALTER_TABLE", support, ops, [q], cols,
                          ("unrecognised actions: " + "; ".join(unsupported)) if unsupported else None)


def _interpret_create(e: exp.Create, text: str) -> Interpretation:
    kind = str(e.args.get("kind") or "").upper()
    if kind == "TABLE":
        t, notes, support = build_table_def(e)
        if t is None:
            return Interpretation("CREATE_TABLE", "UNSUPPORTED", [SchemaOperation(op=OpType.UNSUPPORTED)], reason="; ".join(notes))
        temp = any("temporary" in n for n in notes)
        ops = [] if temp else [SchemaOperation(op=OpType.CREATE_TABLE, schema_name=t.schema_name, table=t.name, table_def=t,
                                               if_not_exists=bool(e.args.get("exists")))]
        return Interpretation("CREATE_TABLE", support, ops, [] if temp else [t.qname],
                              [_qcol(t.schema_name, t.name, c.name) for c in t.columns],
                              "; ".join(notes) or None)
    if kind == "INDEX":
        im, s, tn, conc, exists = _index_from_create(e, "")
        op = SchemaOperation(op=OpType.CREATE_INDEX, schema_name=s, table=tn, index=im, concurrently=conc, if_not_exists=exists)
        return Interpretation("CREATE_INDEX", "SUPPORTED", [op], [qname(s, tn)], [_qcol(s, tn, c) for c in im.columns])
    if kind == "TYPE":
        s, n = _table_ref(e.this)
        expr = e.args.get("expression")
        if isinstance(expr, exp.DataType) and getattr(expr.this, "name", "") == "ENUM":
            vals = [x.name for x in expr.expressions]
            return Interpretation("CREATE_TYPE", "SUPPORTED",
                                  [SchemaOperation(op=OpType.CREATE_ENUM, schema_name=s, enum_name=n, enum_values=vals)])
        return Interpretation("CREATE_TYPE", "UNSUPPORTED", [SchemaOperation(op=OpType.UNSUPPORTED, detail="CREATE TYPE (non-enum)")],
                              reason="only ENUM types are modeled")
    if kind == "SEQUENCE":
        s, n = _table_ref(e.this)
        m = _OWNED_BY.search(_strip_comments(text))
        owned = f"{m.group('t').strip(chr(34)).lower()}.{m.group('c').strip(chr(34)).lower()}" if m else None
        return Interpretation("CREATE_SEQUENCE", "SUPPORTED",
                              [SchemaOperation(op=OpType.CREATE_SEQUENCE, schema_name=s, table=n, sequence_owned_by=owned,
                                               if_not_exists=bool(e.args.get("exists")))])
    if kind == "VIEW":
        s, n = _table_ref(e.this)
        q = e.args.get("expression")
        tables: list[str] = []
        view_cols: list[str] = []
        if isinstance(q, exp.Query):
            ctes = {_ident(c.alias) for c in q.find_all(exp.CTE)}
            alias_map: dict[str, str] = {}
            for t in q.find_all(exp.Table):
                ts, tn = _table_ref(t)
                if tn in ctes:
                    continue
                tables.append(qname(ts, tn))
                alias_map[_ident(t.alias) if t.alias else tn] = qname(ts, tn)
            uniq = list(dict.fromkeys(tables))
            for c in q.find_all(exp.Column):
                cn = _ident(c.this)
                qual = _ident(c.args.get("table")) if c.args.get("table") is not None else None
                tbl = alias_map.get(qual) if qual else (uniq[0] if len(uniq) == 1 else None)
                if tbl:
                    view_cols.append(f"{tbl}.{cn}")
            tables = uniq
        op = SchemaOperation(op=OpType.CREATE_VIEW, schema_name=s, table=n, view_query=_expr_sql(q) if q is not None else None,
                             view_tables=tables, view_columns=list(dict.fromkeys(view_cols)),
                             detail="materialized" if "MATERIALIZED" in text.upper()[:40] else None)
        return Interpretation("CREATE_VIEW", "SUPPORTED" if q is not None else "PARTIAL", [op], [])
    return Interpretation(f"CREATE_{kind or 'UNKNOWN'}", "UNSUPPORTED",
                          [SchemaOperation(op=OpType.UNSUPPORTED, detail=f"CREATE {kind}")],
                          reason=f"CREATE {kind} is not modeled")


def _interpret_drop(e: exp.Drop, text: str) -> Interpretation:
    kind = str(e.args.get("kind") or "").upper()
    targets = e.args.get("tables") or []
    refs = [(_table_ref(t) if isinstance(t, exp.Table) else (DEFAULT_SCHEMA, _ident(t))) for t in targets]
    qs = [qname(s, n) for s, n in refs]
    exists, cascade = bool(e.args.get("exists")), bool(e.args.get("cascade"))
    conc = bool(e.args.get("concurrently"))
    mapping = {"TABLE": OpType.DROP_TABLE, "INDEX": OpType.DROP_INDEX, "TYPE": OpType.DROP_ENUM,
               "SEQUENCE": OpType.DROP_SEQUENCE, "VIEW": OpType.DROP_VIEW}
    if kind in mapping:
        ops = []
        if kind == "TABLE":
            ops.append(SchemaOperation(op=OpType.DROP_TABLE, tables=qs, if_exists=exists, cascade=cascade))
        else:
            for s, n in refs:
                ops.append(SchemaOperation(op=mapping[kind], schema_name=s, table=n, enum_name=n if kind == "TYPE" else None,
                                           constraint_name=n if kind == "INDEX" else None, if_exists=exists,
                                           cascade=cascade, concurrently=conc))
        return Interpretation(f"DROP_{kind}", "SUPPORTED", ops, qs if kind == "TABLE" else [])
    return Interpretation(f"DROP_{kind or 'UNKNOWN'}", "UNSUPPORTED", [SchemaOperation(op=OpType.UNSUPPORTED, detail=f"DROP {kind}")],
                          reason=f"DROP {kind} is not modeled")


def interpret(e: exp.Expression, text: str) -> Interpretation:
    if isinstance(e, exp.Command):
        return _interpret_command(e, text)
    if isinstance(e, exp.Alter):
        return _interpret_alter(e, text)
    if isinstance(e, exp.Create):
        return _interpret_create(e, text)
    if isinstance(e, exp.Drop):
        return _interpret_drop(e, text)
    if isinstance(e, exp.TruncateTable):
        norm = _strip_comments(text).upper()
        refs = [_table_ref(t) for t in e.expressions if isinstance(t, exp.Table)]
        qs = [qname(s, n) for s, n in refs]
        return Interpretation("TRUNCATE", "SUPPORTED",
                              [SchemaOperation(op=OpType.TRUNCATE_TABLE, tables=qs, cascade="CASCADE" in norm)], qs)
    if isinstance(e, exp.Insert):
        target = e.this
        cols: list[str] = []
        if isinstance(target, exp.Schema):
            cols = [_ident(c) for c in target.expressions]
            target = target.this
        s, n = _table_ref(target)
        return Interpretation("INSERT", "SUPPORTED",
                              [SchemaOperation(op=OpType.DATA_INSERT, schema_name=s, table=n, columns_written=cols)],
                              [qname(s, n)], [_qcol(s, n, c) for c in cols])
    if isinstance(e, exp.Update):
        s, n = _table_ref(e.this)
        written = []
        for a in e.expressions:
            if isinstance(a, exp.EQ):
                written.append(_ident(a.this))
        return Interpretation("UPDATE", "SUPPORTED",
                              [SchemaOperation(op=OpType.DATA_UPDATE, schema_name=s, table=n, has_where=e.args.get("where") is not None,
                                               columns_written=written, only_fills_nulls=_only_fills_nulls(e, written))],
                              [qname(s, n)], [_qcol(s, n, c) for c in written])
    if isinstance(e, exp.Delete):
        s, n = _table_ref(e.this)
        return Interpretation("DELETE", "SUPPORTED",
                              [SchemaOperation(op=OpType.DATA_DELETE, schema_name=s, table=n, has_where=e.args.get("where") is not None)],
                              [qname(s, n)])
    if isinstance(e, exp.Merge):
        s, n = _table_ref(e.this) if isinstance(e.this, exp.Table) else (DEFAULT_SCHEMA, "?")
        return Interpretation("MERGE", "PARTIAL", [SchemaOperation(op=OpType.DATA_MERGE, schema_name=s, table=n)], [qname(s, n)],
                              reason="MERGE is detected but its row effects are not modeled")
    if isinstance(e, exp.Comment):
        return Interpretation("COMMENT", "SUPPORTED", [SchemaOperation(op=OpType.COMMENT)])
    if isinstance(e, (exp.Transaction, exp.Commit, exp.Rollback)):
        return Interpretation("TRANSACTION", "SUPPORTED",
                              [SchemaOperation(op=OpType.TRANSACTION, detail=type(e).__name__.upper())])
    if isinstance(e, exp.Set):
        return Interpretation("SET", "SUPPORTED", [SchemaOperation(op=OpType.SESSION_SETTING, detail=_expr_sql(e))])
    if isinstance(e, exp.Select):
        return Interpretation("SELECT", "PARTIAL", [SchemaOperation(op=OpType.UNSUPPORTED, detail="SELECT in migration")],
                              reason="SELECT inside a migration may call side-effecting functions; reviewed by the execution policy")
    return Interpretation(type(e).__name__.upper(), "UNSUPPORTED", [SchemaOperation(op=OpType.UNSUPPORTED, detail=type(e).__name__)],
                          reason=f"{type(e).__name__} is not modeled")


# ----------------------------------------------------------------------------
# public API
# ----------------------------------------------------------------------------
_HEADER_REV = re.compile(r"^\s*--\s*(?:ss:)?(?:revision|id)\s*[:=]\s*([\w.\-]+)\s*$", re.IGNORECASE | re.MULTILINE)
_HEADER_PARENT = re.compile(r"^\s*--\s*(?:ss:)?(?:down_revision|parent)\s*[:=]\s*([\w.\-]+|none)\s*$", re.IGNORECASE | re.MULTILINE)


def parse_statement(raw: RawStatement, *, index: int, ordinal: int, filename: str, migration_id: str | None) -> ParsedStatement:
    base = dict(index=index, ordinal_in_file=ordinal, migration_file=filename, migration_id=migration_id, sql=raw.text,
                line_start=raw.line_start, line_end=raw.line_end, offset_start=raw.start, offset_end=raw.end, comments=raw.comments)
    if len(raw.text) > MAX_STATEMENT_CHARS:
        return ParsedStatement(**base, kind="UNSUPPORTED", support="UNSUPPORTED",
                               unsupported_reason="statement exceeds size limit", operations=[SchemaOperation(op=OpType.UNSUPPORTED)])
    try:
        tree = sqlglot.parse_one(raw.text, dialect=DIALECT)
    except (ParseError, TokenError, SqlglotError) as ex:
        return ParsedStatement(**base, kind="PARSE_ERROR", support="PARSE_ERROR",
                               error=str(ex).splitlines()[0][:300] if str(ex) else "parse error",
                               operations=[SchemaOperation(op=OpType.UNSUPPORTED, detail="parse error")])
    except Exception as ex:  # noqa: BLE001 - parser must never crash the pipeline
        return ParsedStatement(**base, kind="PARSE_ERROR", support="PARSE_ERROR", error=f"{type(ex).__name__}: {str(ex)[:200]}",
                               operations=[SchemaOperation(op=OpType.UNSUPPORTED, detail="parser exception")])
    if tree is None:
        return ParsedStatement(**base, kind="EMPTY", support="SUPPORTED")
    try:
        it = interpret(tree, raw.text)
    except Exception as ex:  # noqa: BLE001
        return ParsedStatement(**base, kind="PARSE_ERROR", support="PARSE_ERROR",
                               error=f"interpretation failed: {type(ex).__name__}: {str(ex)[:200]}",
                               operations=[SchemaOperation(op=OpType.UNSUPPORTED, detail="interpretation failure")])
    return ParsedStatement(**base, kind=it.kind, support=it.support, operations=it.ops, tables=it.tables,
                           columns=it.columns, unsupported_reason=it.reason if it.support in ("UNSUPPORTED", "PARTIAL") else None)


def parse_sql_text(sql: str, *, filename: str = "<inline>", migration_id: str | None = None, start_index: int = 0) -> ParsedMigration:
    """Parse a raw SQL migration/schema file into a :class:`ParsedMigration`."""
    ident = migration_id or re.sub(r"\.sql$", "", filename.rsplit("/", 1)[-1], flags=re.IGNORECASE)
    header = sql[:2000]
    rev = _HEADER_REV.search(header)
    par = _HEADER_PARENT.search(header)
    explicit = bool(rev or par)
    pm = ParsedMigration(filename=filename, identifier=(rev.group(1) if rev else ident),
                         parent_identifier=(None if (par and par.group(1).lower() == "none") else (par.group(1) if par else None)),
                         kind="sql", sha256=hashlib.sha256(sql.encode("utf-8", "replace")).hexdigest(), metadata_explicit=explicit)
    raws, err = split_statements(sql)
    if err:
        pm.errors.append(err)
    for i, raw in enumerate(raws):
        pm.statements.append(parse_statement(raw, index=start_index + i, ordinal=i, filename=filename, migration_id=pm.identifier))
    for s in pm.statements:
        if s.support == "PARSE_ERROR":
            pm.errors.append(f"statement {s.ordinal_in_file + 1} (line {s.line_start}): {s.error}")
        if s.support == "UNSUPPORTED":
            pm.unresolved_operations.append(f"statement {s.ordinal_in_file + 1} (line {s.line_start}): {s.unsupported_reason}")
    return pm
