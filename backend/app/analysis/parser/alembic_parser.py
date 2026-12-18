"""Static extraction of SQL operations from Alembic revision files.

Alembic migration modules are Python.  They are **never imported or executed**:
the file is parsed with :mod:`ast`, the ``revision`` / ``down_revision`` metadata
is read from simple assignments and the ``upgrade()`` body is translated into
equivalent PostgreSQL statements (which then go through the normal SQL parser).
Anything dynamic (loops, computed names, unknown types, unknown ``op`` calls) is
reported as an *unresolved* operation rather than guessed.
"""

from __future__ import annotations

import ast
import hashlib
from typing import Any

from app.analysis.parser.operations import OpType, ParsedMigration, ParsedStatement, SchemaOperation
from app.analysis.parser.sql_parser import RawStatement, parse_statement


class Unresolved(Exception):
    pass


_SIMPLE_TYPES = {
    "Integer": "INTEGER", "INTEGER": "INTEGER", "SmallInteger": "SMALLINT", "SMALLINT": "SMALLINT",
    "BigInteger": "BIGINT", "BIGINT": "BIGINT", "Text": "TEXT", "TEXT": "TEXT", "UnicodeText": "TEXT",
    "Boolean": "BOOLEAN", "BOOLEAN": "BOOLEAN", "Date": "DATE", "DATE": "DATE", "Float": "DOUBLE PRECISION",
    "FLOAT": "DOUBLE PRECISION", "REAL": "REAL", "LargeBinary": "BYTEA", "BYTEA": "BYTEA", "UUID": "UUID",
    "Uuid": "UUID", "JSON": "JSON", "JSONB": "JSONB", "Interval": "INTERVAL", "INET": "INET", "CIDR": "CIDR",
    "Time": "TIME", "TIME": "TIME",
}


def _src(node: ast.AST) -> str:
    try:
        return ast.unparse(node)
    except Exception:  # noqa: BLE001
        return "<expr>"


def _call_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call):
        f = node.func
        if isinstance(f, ast.Attribute):
            return f.attr
        if isinstance(f, ast.Name):
            return f.id
    return None


class _Env:
    def __init__(self, tree: ast.Module):
        self.consts: dict[str, Any] = {}
        for n in tree.body:
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                try:
                    self.consts[n.targets[0].id] = self.value(n.value)
                except Unresolved:
                    pass
            elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.value is not None:
                try:
                    self.consts[n.target.id] = self.value(n.value)
                except Unresolved:
                    pass

    def value(self, node: ast.AST) -> Any:
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in self.consts:
                return self.consts[node.id]
            raise Unresolved(f"name '{node.id}' is not a module-level constant")
        if isinstance(node, (ast.List, ast.Tuple)):
            return [self.value(e) for e in node.elts]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            a, b = self.value(node.left), self.value(node.right)
            if isinstance(a, str) and isinstance(b, str):
                return a + b
            raise Unresolved("non-string concatenation")
        if isinstance(node, ast.JoinedStr):
            parts = []
            for v in node.values:
                if isinstance(v, ast.Constant):
                    parts.append(str(v.value))
                elif isinstance(v, ast.FormattedValue):
                    parts.append(str(self.value(v.value)))
            return "".join(parts)
        if isinstance(node, ast.Call):
            nm = _call_name(node)
            if nm == "text" and node.args:
                return self.value(node.args[0])
            if nm == "format" and isinstance(node.func, ast.Attribute):
                raise Unresolved("str.format is not resolved")
        raise Unresolved(f"expression not statically resolvable: {_src(node)[:80]}")


def _kw(call: ast.Call, name: str, default=...):
    for k in call.keywords:
        if k.arg == name:
            return k.value
    if default is ...:
        return None
    return default


def _quote(ident: str) -> str:
    if ident and ident.replace("_", "a").isalnum() and ident == ident.lower() and not ident[0].isdigit():
        return ident
    return '"' + ident.replace('"', '""') + '"'


def _qtable(name: str, schema: str | None) -> str:
    return f"{_quote(schema)}.{_quote(name)}" if schema else _quote(name)


def _lit(v: Any) -> str:
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if v is None:
        return "NULL"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


class _Translator:
    def __init__(self, env: _Env):
        self.env = env
        self.pre: list[str] = []  # statements that must precede (e.g. CREATE TYPE)

    # -- types ------------------------------------------------------------------------
    def sa_type(self, node: ast.AST) -> str:
        if isinstance(node, ast.Name):
            nm, call = node.id, None
        elif isinstance(node, ast.Attribute):
            nm, call = node.attr, None
        elif isinstance(node, ast.Call):
            nm, call = _call_name(node) or "", node
        else:
            raise Unresolved(f"type expression not understood: {_src(node)[:60]}")
        args = [self.env.value(a) for a in call.args] if call else []
        if nm in ("String", "Unicode", "VARCHAR", "CHAR"):
            n = args[0] if args and isinstance(args[0], int) else None
            base = "CHAR" if nm == "CHAR" else "VARCHAR"
            return f"{base}({n})" if n else base
        if nm in ("Numeric", "DECIMAL", "NUMERIC"):
            nums = [a for a in args if isinstance(a, int)]
            return f"NUMERIC({','.join(map(str, nums))})" if nums else "NUMERIC"
        if nm in ("DateTime", "TIMESTAMP"):
            tz = call is not None and _kw(call, "timezone") is not None and self.env.value(_kw(call, "timezone")) is True
            return "TIMESTAMP WITH TIME ZONE" if tz else "TIMESTAMP"
        if nm == "ARRAY":
            if not call or not call.args:
                raise Unresolved("ARRAY without item type")
            return self.sa_type(call.args[0]) + "[]"
        if nm == "Enum" and call is not None:
            vals = [a for a in args if isinstance(a, str)]
            name = _kw(call, "name")
            if not vals or name is None:
                raise Unresolved("Enum requires literal labels and a name")
            ename = self.env.value(name)
            lits = ", ".join(_lit(v) for v in vals)
            self.pre.append(f"CREATE TYPE {_quote(ename)} AS ENUM ({lits})")
            return _quote(ename)
        if nm in _SIMPLE_TYPES:
            return _SIMPLE_TYPES[nm]
        raise Unresolved(f"SQLAlchemy type '{nm}' is not mapped")

    # -- columns -------------------------------------------------------------------------
    def server_default(self, node: ast.AST) -> str:
        if isinstance(node, ast.Call) and _call_name(node) == "text":
            return str(self.env.value(node))
        v = self.env.value(node)
        return _lit(v)

    def column(self, call: ast.Call, *, in_create: bool) -> tuple[str, list[str]]:
        if _call_name(call) != "Column":
            raise Unresolved(f"expected sa.Column(...), got {_src(call)[:60]}")
        name = self.env.value(call.args[0])
        type_node = call.args[1] if len(call.args) > 1 else None
        pk = bool(self.env.value(_kw(call, "primary_key"))) if _kw(call, "primary_key") is not None else False
        nullable_node = _kw(call, "nullable")
        nullable = (self.env.value(nullable_node) if nullable_node is not None else (not pk))
        typ = self.sa_type(type_node) if type_node is not None else None
        if typ is None:
            raise Unresolved(f"column {name}: no type")
        auto = _kw(call, "autoincrement")
        auto_v = self.env.value(auto) if auto is not None else None
        if in_create and pk and typ in ("INTEGER", "BIGINT", "SMALLINT") and auto_v is not False:
            typ = {"INTEGER": "SERIAL", "BIGINT": "BIGSERIAL", "SMALLINT": "SMALLSERIAL"}[typ]
        parts = [_quote(name), typ]
        extra: list[str] = []
        if not nullable and not pk:
            parts.append("NOT NULL")
        sd = _kw(call, "server_default")
        if sd is not None:
            parts.append("DEFAULT " + self.server_default(sd))
        if pk:
            parts.append("PRIMARY KEY")
        if _kw(call, "unique") is not None and self.env.value(_kw(call, "unique")) is True:
            parts.append("UNIQUE")
        for a in call.args[2:]:
            if isinstance(a, ast.Call) and _call_name(a) == "ForeignKey":
                target = str(self.env.value(a.args[0]))
                t, _, c = target.rpartition(".")
                ref = f"REFERENCES {t}({c})"
                for k, sql in (("ondelete", "ON DELETE"), ("onupdate", "ON UPDATE")):
                    v = _kw(a, k)
                    if v is not None:
                        ref += f" {sql} {self.env.value(v)}"
                parts.append(ref)
            elif isinstance(a, ast.Call) and _call_name(a) == "CheckConstraint":
                parts.append(f"CHECK ({self.env.value(a.args[0])})")
            else:
                raise Unresolved(f"column {name}: positional argument not understood: {_src(a)[:60]}")
        return " ".join(parts), extra

    def table_element(self, node: ast.AST) -> str | tuple[str, str]:
        nm = _call_name(node)
        assert isinstance(node, ast.Call)
        cols_of = lambda n: ", ".join(_quote(x) for x in self.env.value(n))
        name_kw = _kw(node, "name")
        prefix = f"CONSTRAINT {_quote(self.env.value(name_kw))} " if name_kw is not None else ""
        if nm == "PrimaryKeyConstraint":
            return f"{prefix}PRIMARY KEY ({', '.join(_quote(str(self.env.value(a))) for a in node.args)})"
        if nm == "UniqueConstraint":
            return f"{prefix}UNIQUE ({', '.join(_quote(str(self.env.value(a))) for a in node.args)})"
        if nm == "CheckConstraint":
            return f"{prefix}CHECK ({self.env.value(node.args[0])})"
        if nm == "ForeignKeyConstraint":
            local = cols_of(node.args[0])
            refs = [str(x) for x in self.env.value(node.args[1])]
            tbl = refs[0].rsplit(".", 1)[0]
            rcols = ", ".join(_quote(r.rsplit(".", 1)[1]) for r in refs)
            sql = f"{prefix}FOREIGN KEY ({local}) REFERENCES {tbl}({rcols})"
            for k, s in (("ondelete", "ON DELETE"), ("onupdate", "ON UPDATE")):
                v = _kw(node, k)
                if v is not None:
                    sql += f" {s} {self.env.value(v)}"
            return sql
        if nm == "Index":
            iname = self.env.value(node.args[0])
            cols = ", ".join(_quote(str(self.env.value(a))) for a in node.args[1:])
            uniq = "UNIQUE " if _kw(node, "unique") is not None and self.env.value(_kw(node, "unique")) is True else ""
            return ("INDEX", f"CREATE {uniq}INDEX {_quote(iname)} ON {{table}} ({cols})")
        raise Unresolved(f"table element not understood: {_src(node)[:60]}")

    # -- operations -----------------------------------------------------------------------
    def translate(self, name: str, call: ast.Call, batch_table: str | None) -> list[str]:
        self.pre = []
        a = list(call.args)
        schema_node = _kw(call, "schema")
        schema = self.env.value(schema_node) if schema_node is not None else None
        if batch_table is not None and name != "create_table":
            a.insert(0, ast.Constant(batch_table))

        def tbl(i: int = 0) -> str:
            return _qtable(str(self.env.value(a[i])), schema)

        if name == "create_table":
            tname = _qtable(str(self.env.value(a[0])), schema)
            elems, post = [], []
            for el in a[1:]:
                if _call_name(el) == "Column":
                    elems.append(self.column(el, in_create=True)[0])  # type: ignore[arg-type]
                else:
                    r = self.table_element(el)
                    if isinstance(r, tuple):
                        post.append(r[1].format(table=tname))
                    else:
                        elems.append(r)
            return [*self.pre, f"CREATE TABLE {tname} ({', '.join(elems)})", *post]
        if name == "drop_table":
            return [f"DROP TABLE {tbl()}"]
        if name == "rename_table":
            return [f"ALTER TABLE {tbl()} RENAME TO {_quote(str(self.env.value(a[1])))}"]
        if name == "add_column":
            col_sql, _ = self.column(a[1], in_create=False)  # type: ignore[arg-type]
            return [*self.pre, f"ALTER TABLE {tbl()} ADD COLUMN {col_sql}"]
        if name == "drop_column":
            return [f"ALTER TABLE {tbl()} DROP COLUMN {_quote(str(self.env.value(a[1])))}"]
        if name == "alter_column":
            t, col = tbl(), _quote(str(self.env.value(a[1])))
            out: list[str] = []
            tn = _kw(call, "type_")
            if tn is not None:
                using = _kw(call, "postgresql_using")
                u = f" USING {self.env.value(using)}" if using is not None else ""
                out.append(f"ALTER TABLE {t} ALTER COLUMN {col} TYPE {self.sa_type(tn)}{u}")
            nl = _kw(call, "nullable")
            if nl is not None:
                out.append(f"ALTER TABLE {t} ALTER COLUMN {col} {'DROP' if self.env.value(nl) else 'SET'} NOT NULL")
            for k in call.keywords:
                if k.arg == "server_default":
                    if isinstance(k.value, ast.Constant) and k.value.value is None:
                        out.append(f"ALTER TABLE {t} ALTER COLUMN {col} DROP DEFAULT")
                    else:
                        out.append(f"ALTER TABLE {t} ALTER COLUMN {col} SET DEFAULT {self.server_default(k.value)}")
            nn = _kw(call, "new_column_name")
            if nn is not None:
                out.append(f"ALTER TABLE {t} RENAME COLUMN {col} TO {_quote(str(self.env.value(nn)))}")
            if not out:
                raise Unresolved("alter_column without a recognised change")
            return [*self.pre, *out]
        if name == "create_index":
            iname = self.env.value(a[0]) if a[0] is not None else None
            table = _qtable(str(self.env.value(a[1])), schema)
            cols = ", ".join(_quote(str(c)) for c in self.env.value(a[2]))
            uniq = "UNIQUE " if _kw(call, "unique") is not None and self.env.value(_kw(call, "unique")) is True else ""
            conc = "CONCURRENTLY " if _kw(call, "postgresql_concurrently") is not None and \
                self.env.value(_kw(call, "postgresql_concurrently")) is True else ""
            where = _kw(call, "postgresql_where")
            w = f" WHERE {self.env.value(where)}" if where is not None else ""
            return [f"CREATE {uniq}INDEX {conc}{_quote(str(iname))} ON {table} ({cols}){w}"]
        if name == "drop_index":
            conc = "CONCURRENTLY " if _kw(call, "postgresql_concurrently") is not None and \
                self.env.value(_kw(call, "postgresql_concurrently")) is True else ""
            return [f"DROP INDEX {conc}{_quote(str(self.env.value(a[0])))}"]
        if name == "create_foreign_key":
            cname, src, ref = self.env.value(a[0]), _qtable(str(self.env.value(a[1])), schema), str(self.env.value(a[2]))
            lcols = ", ".join(_quote(c) for c in self.env.value(a[3]))
            rcols = ", ".join(_quote(c) for c in self.env.value(a[4]))
            sql = f"ALTER TABLE {src} ADD CONSTRAINT {_quote(str(cname))} FOREIGN KEY ({lcols}) REFERENCES {ref} ({rcols})"
            for k, s in (("ondelete", "ON DELETE"), ("onupdate", "ON UPDATE")):
                v = _kw(call, k)
                if v is not None:
                    sql += f" {s} {self.env.value(v)}"
            return [sql]
        if name in ("create_unique_constraint", "create_primary_key"):
            kind = "UNIQUE" if name == "create_unique_constraint" else "PRIMARY KEY"
            cols = ", ".join(_quote(c) for c in self.env.value(a[2]))
            return [f"ALTER TABLE {_qtable(str(self.env.value(a[1])), schema)} ADD CONSTRAINT {_quote(str(self.env.value(a[0])))} {kind} ({cols})"]
        if name == "create_check_constraint":
            return [f"ALTER TABLE {_qtable(str(self.env.value(a[1])), schema)} ADD CONSTRAINT "
                    f"{_quote(str(self.env.value(a[0])))} CHECK ({self.env.value(a[2])})"]
        if name == "drop_constraint":
            return [f"ALTER TABLE {_qtable(str(self.env.value(a[1])), schema)} DROP CONSTRAINT {_quote(str(self.env.value(a[0])))}"]
        if name == "execute":
            v = self.env.value(a[0])
            if not isinstance(v, str):
                raise Unresolved("op.execute argument is not a string")
            return [v]
        raise Unresolved(f"op.{name} is not supported by the static Alembic translator")


def _revision_meta(tree: ast.Module, env: _Env) -> tuple[str | None, list[str], bool]:
    rev, down, explicit = None, [], False
    for n in tree.body:
        target, value = None, None
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            target, value = n.targets[0].id, n.value
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.value is not None:
            target, value = n.target.id, n.value
        if target == "revision":
            try:
                rev = str(env.value(value))
                explicit = True
            except Unresolved:
                rev = None
        elif target == "down_revision":
            try:
                v = env.value(value)
                down = [] if v is None else ([str(x) for x in v] if isinstance(v, list) else [str(v)])
            except Unresolved:
                down = []
    return rev, down, explicit


def parse_alembic_source(source: str, filename: str, start_index: int = 0) -> ParsedMigration:
    sha = hashlib.sha256(source.encode("utf-8", "replace")).hexdigest()
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as ex:
        return ParsedMigration(filename=filename, identifier=filename.rsplit("/", 1)[-1].removesuffix(".py"), kind="alembic",
                               sha256=sha, errors=[f"Python syntax error at line {ex.lineno}: {ex.msg}"])
    env = _Env(tree)
    rev, down, explicit = _revision_meta(tree, env)
    stem = filename.rsplit("/", 1)[-1].removesuffix(".py")
    pm = ParsedMigration(filename=filename, identifier=rev or stem, parent_identifier=down[0] if down else None, kind="alembic",
                         sha256=sha, metadata_explicit=explicit, merge_parents=down[1:])
    if rev is None:
        pm.errors.append("no static 'revision' assignment found; using file name as identifier")
    upgrade = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "upgrade"), None)
    if upgrade is None:
        pm.errors.append("no upgrade() function found")
        return pm
    tr = _Translator(env)
    idx = start_index
    ordinal = 0

    def emit_sql(sqls: list[str], call: ast.Call) -> None:
        nonlocal idx, ordinal
        seg = (ast.get_source_segment(source, call) or _src(call))[:500]
        for sql in sqls:
            raw = RawStatement(text=sql.strip().rstrip(";"), start=0, end=len(sql), line_start=call.lineno,
                               line_end=getattr(call, "end_lineno", call.lineno) or call.lineno)
            st = parse_statement(raw, index=idx, ordinal=ordinal, filename=filename, migration_id=pm.identifier)
            st.synthesized_from = seg
            pm.statements.append(st)
            idx += 1
            ordinal += 1

    def emit_unresolved(call: ast.AST, reason: str) -> None:
        nonlocal idx, ordinal
        seg = (ast.get_source_segment(source, call) or _src(call))[:500]
        ln = getattr(call, "lineno", 0)
        st = ParsedStatement(index=idx, ordinal_in_file=ordinal, migration_file=filename, migration_id=pm.identifier, sql=seg,
                             kind="UNRESOLVED_ALEMBIC_OPERATION", support="UNSUPPORTED", line_start=ln,
                             line_end=getattr(call, "end_lineno", ln) or ln, synthesized_from=seg, unresolved=True,
                             unsupported_reason=reason, operations=[SchemaOperation(op=OpType.UNSUPPORTED, detail=reason)])
        pm.statements.append(st)
        pm.unresolved_operations.append(f"line {ln}: {reason}")
        idx += 1
        ordinal += 1

    def visit(body: list[ast.stmt], batch_table: str | None, dynamic: bool) -> None:
        for node in body:
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                call = node.value
                f = call.func
                if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
                    owner = f.value.id
                    if owner == "op" or (batch_table is not None and owner == batch_var[0]):
                        if dynamic:
                            emit_unresolved(call, f"op.{f.attr} inside a loop is dynamically generated")
                            continue
                        try:
                            sqls = tr.translate(f.attr, call, batch_table if owner != "op" else None)
                            emit_sql(sqls, call)
                        except Unresolved as ex:
                            emit_unresolved(call, str(ex))
                        except Exception as ex:  # noqa: BLE001
                            emit_unresolved(call, f"{type(ex).__name__}: {str(ex)[:120]}")
                        continue
            if isinstance(node, ast.With):
                handled = False
                for item in node.items:
                    ce = item.context_expr
                    if isinstance(ce, ast.Call) and isinstance(ce.func, ast.Attribute) and ce.func.attr == "batch_alter_table" \
                            and isinstance(item.optional_vars, ast.Name):
                        try:
                            tname = str(env.value(ce.args[0]))
                            batch_var[0] = item.optional_vars.id
                            visit(node.body, tname, dynamic)
                            handled = True
                        except Unresolved as ex:
                            emit_unresolved(ce, str(ex))
                            handled = True
                if not handled:
                    visit(node.body, batch_table, dynamic)
            elif isinstance(node, (ast.For, ast.While, ast.AsyncFor)):
                visit(node.body, batch_table, True)
            elif isinstance(node, ast.If):
                visit(node.body, batch_table, dynamic)
                visit(node.orelse, batch_table, dynamic)
            elif isinstance(node, ast.Try):
                visit(node.body, batch_table, dynamic)
            elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                # a call that is not op.* (helper function, etc.) may run schema operations
                nm = _call_name(node.value)
                if nm and nm not in ("print", "pass"):
                    emit_unresolved(node.value, f"call to '{nm}()' inside upgrade() is not statically analysed")

    batch_var = [""]
    visit(upgrade.body, None, False)
    for s in pm.statements:
        if s.support == "PARSE_ERROR":
            pm.errors.append(f"line {s.line_start}: synthesized SQL failed to parse: {s.error}")
    return pm
