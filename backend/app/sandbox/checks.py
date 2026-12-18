"""Compatibility checks evaluated against a (sandbox) catalog schema: application SQL via PREPARE, ORM models, data facts."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import psycopg
from psycopg import sql as pgsql

from app.analysis.dependencies.models import CodeDependency, ModelDef
from app.analysis.parser.types import classify_type_change
from app.analysis.schema.changes import ChangeType, SchemaChange
from app.analysis.schema.model import SchemaModel
from app.sandbox.policy import Verdict, evaluate_statement

# SQLSTATEs that mean "the statement no longer matches the schema" (as opposed to environment / typing-inference noise).
INCOMPATIBLE_SQLSTATES = {"42703": "undefined_column", "42P01": "undefined_table", "42883": "undefined_function",
                          "42804": "datatype_mismatch", "42846": "cannot_coerce", "42P10": "invalid_column_reference",
                          "42809": "wrong_object_type", "42702": "ambiguous_column", "42P02": "undefined_parameter"}
DML_LEADS = ("select", "with", "insert", "update", "delete", "values", "merge", "table")


@dataclass
class QueryCheck:
    dep_id: str
    file: str
    line: int
    function: str | None
    table: str | None
    status: str  # OK | INCOMPATIBLE | ERROR_OTHER | SKIPPED
    sqlstate: str | None = None
    message: str | None = None
    reason: str | None = None  # why skipped

    def as_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class OrmIssue:
    model: str
    file: str
    line: int
    table: str | None
    code: str  # MISSING_TABLE | MISSING_COLUMN | TYPE_MISMATCH | NULLABILITY_MISMATCH | REQUIRED_COLUMN_NOT_MAPPED
    column: str | None
    detail: str

    def key(self) -> tuple:
        return (self.model, self.code, self.column)

    def as_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class DepCheckSet:
    checks: list[QueryCheck] = field(default_factory=list)


# --------------------------------------------------------------------------------------------------------------
# application SQL -> PREPARE
# --------------------------------------------------------------------------------------------------------------
_MASK = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|--[^\n]*|/\*.*?\*/|\$([A-Za-z_]\w*)?\$.*?\$\1\$", re.DOTALL)


def _convert_params(sql: str, style: str | None) -> tuple[str | None, str | None]:
    """Rewrite client-side placeholders to PostgreSQL $n.  Returns (sql, skip_reason)."""
    if style is None or style == "numeric":
        return sql, None
    if style == "qmark":
        return None, "'?' placeholders are ambiguous with jsonb operators; not validated"
    masked = _MASK.sub(lambda m: " " * len(m.group(0)), sql)
    names: dict[str, int] = {}
    out, last = [], 0
    if style == "named":
        pat = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)")
        for m in pat.finditer(masked):
            n = names.setdefault(m.group(1), len(names) + 1)
            out.append(sql[last:m.start()])
            out.append(f"${n}")
            last = m.end()
    elif style == "pyformat":
        for m in re.finditer(r"%\((\w+)\)s", masked):
            n = names.setdefault(m.group(1), len(names) + 1)
            out.append(sql[last:m.start()])
            out.append(f"${n}")
            last = m.end()
    else:  # format: %s
        i = 0
        for m in re.finditer(r"(?<!%)%s", masked):
            i += 1
            out.append(sql[last:m.start()])
            out.append(f"${i}")
            last = m.end()
    out.append(sql[last:])
    return "".join(out).replace("%%", "%"), None


def validate_application_sql(conn: psycopg.Connection, deps: list[CodeDependency]) -> list[QueryCheck]:
    """PREPARE every complete, resolvable SQL string against the connection's schema.  Never executes application SQL."""
    out: list[QueryCheck] = []
    seen: dict[str, QueryCheck] = {}
    for d in deps:
        if d.operation in ("MODEL_DEFINITION", "FOREIGN_KEY") or not d.sql:
            continue
        base = dict(dep_id=d.dep_id, file=d.file, line=d.line, function=d.function, table=d.table)
        converted, why = _convert_params(d.sql, d.param_style)
        if converted is None:
            out.append(QueryCheck(**base, status="SKIPPED", reason=why))
            continue
        key = converted
        if key in seen:
            c = seen[key]
            out.append(QueryCheck(**base, status=c.status, sqlstate=c.sqlstate, message=c.message, reason=c.reason))
            continue
        pol = evaluate_statement(converted)
        lead = converted.lstrip().split(None, 1)[0].lower() if converted.strip() else ""
        if pol.verdict != Verdict.ALLOW or lead not in DML_LEADS:
            qc = QueryCheck(**base, status="SKIPPED", reason=f"not validated: policy {pol.verdict.value} ({pol.category}) / form '{lead}'")
        else:
            qc = _prepare_one(conn, converted, base)
        seen[key] = qc
        out.append(qc)
    return out


def _prepare_one(conn: psycopg.Connection, sql: str, base: dict) -> QueryCheck:
    try:
        conn.execute("PREPARE ss_chk AS " + sql)
        conn.execute("DEALLOCATE ss_chk")
        return QueryCheck(**base, status="OK")
    except psycopg.Error as ex:
        st = getattr(ex, "sqlstate", None)
        try:
            conn.execute("DEALLOCATE ALL")
        except psycopg.Error:
            pass
        msg = str(ex).splitlines()[0][:300] if str(ex) else type(ex).__name__
        return QueryCheck(**base, status="INCOMPATIBLE" if st in INCOMPATIBLE_SQLSTATES else "ERROR_OTHER", sqlstate=st, message=msg)


def introduced(before: list[QueryCheck], after: list[QueryCheck]) -> list[QueryCheck]:
    b = {c.dep_id: c for c in before}
    return [c for c in after if c.status == "INCOMPATIBLE" and (c.dep_id not in b or b[c.dep_id].status != "INCOMPATIBLE")]


# --------------------------------------------------------------------------------------------------------------
# existence checks for structured dependencies (tables / columns referenced by code)
# --------------------------------------------------------------------------------------------------------------
def structural_dependency_issues(deps: list[CodeDependency], schema: SchemaModel) -> list[dict]:
    issues = []
    for d in deps:
        if d.operation in ("MODEL_DEFINITION", "FOREIGN_KEY", "UNKNOWN") or not d.table or d.confidence == "UNRESOLVED":
            continue
        t = schema.find_table(f"{d.schema_name}.{d.table}")
        if t is None:
            issues.append({"dep_id": d.dep_id, "file": d.file, "line": d.line, "function": d.function, "code": "MISSING_TABLE",
                           "table": d.table, "column": None})
            continue
        for c in d.columns:
            if c != "*" and t.column(c) is None:
                issues.append({"dep_id": d.dep_id, "file": d.file, "line": d.line, "function": d.function, "code": "MISSING_COLUMN",
                               "table": d.table, "column": c})
    return issues


def new_structural_issues(before: list[dict], after: list[dict]) -> list[dict]:
    b = {(i["dep_id"], i["code"], i["column"]) for i in before}
    return [i for i in after if (i["dep_id"], i["code"], i["column"]) not in b]


# --------------------------------------------------------------------------------------------------------------
# ORM model compatibility
# --------------------------------------------------------------------------------------------------------------
def orm_issues(models: list[ModelDef], schema: SchemaModel) -> list[OrmIssue]:
    out: list[OrmIssue] = []
    for m in models:
        if not m.table or m.kind != "DECLARATIVE" and m.kind != "CORE_TABLE":
            continue
        t = schema.find_table(f"{m.schema_name}.{m.table}")
        if t is None:
            out.append(OrmIssue(m.class_name, m.file, m.line, m.table, "MISSING_TABLE", None, f"model maps to table {m.table!r} which does not exist"))
            continue
        mapped = set()
        for c in m.columns:
            mapped.add(c.column)
            dc = t.column(c.column)
            if dc is None:
                out.append(OrmIssue(m.class_name, m.file, c.line or m.line, m.table, "MISSING_COLUMN", c.column,
                                    f"model column {m.class_name}.{c.attr} maps to {m.table}.{c.column}, which does not exist; loading the entity will fail"))
                continue
            if c.data_type and c.data_type != dc.data_type:
                k = classify_type_change(c.data_type, dc.data_type).kind
                if k in ("CONVERSION", "UNKNOWN"):
                    out.append(OrmIssue(m.class_name, m.file, c.line or m.line, m.table, "TYPE_MISMATCH", c.column,
                                        f"model declares {c.data_type}, database column is {dc.data_type}"))
            if c.nullable is True and not dc.nullable and dc.default is None and not c.primary_key:
                out.append(OrmIssue(m.class_name, m.file, c.line or m.line, m.table, "NULLABILITY_MISMATCH", c.column,
                                    f"model allows NULL for {c.column} but the database column is NOT NULL with no default"))
        if m.resolved:
            for dc in t.columns:
                if dc.name not in mapped and not dc.nullable and dc.default is None and not (dc.serial or dc.identity or dc.generated_expr):
                    out.append(OrmIssue(m.class_name, m.file, m.line, m.table, "REQUIRED_COLUMN_NOT_MAPPED", dc.name,
                                        f"database column {m.table}.{dc.name} is NOT NULL without default but is not mapped; ORM inserts will fail"))
    return out


def new_orm_issues(before: list[OrmIssue], after: list[OrmIssue]) -> list[OrmIssue]:
    b = {i.key() for i in before}
    return [i for i in after if i.key() not in b]


# --------------------------------------------------------------------------------------------------------------
# data facts (executed against the sandbox *before* each statement, so each fact reflects the state that statement sees)
# --------------------------------------------------------------------------------------------------------------
def _ident(schema: str, table: str) -> pgsql.Composed:
    return pgsql.SQL(".").join([pgsql.Identifier(schema), pgsql.Identifier(table)])


def _count(conn: psycopg.Connection, q: pgsql.Composable, params=None) -> int | None:
    """Run a COUNT query; inside an open migration transaction it is wrapped in a savepoint so a failing fact query cannot abort the migration."""
    in_tx = conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE
    try:
        if in_tx:
            conn.execute("SAVEPOINT ss_fact")
        row = conn.execute(q, params).fetchone()
        if in_tx:
            conn.execute("RELEASE SAVEPOINT ss_fact")
        return int(row[0]) if row else None
    except psycopg.Error:
        if in_tx:
            try:
                conn.execute("ROLLBACK TO SAVEPOINT ss_fact")
                conn.execute("RELEASE SAVEPOINT ss_fact")
            except psycopg.Error:
                pass
        return None


def collect_facts(conn: psycopg.Connection, changes: list[SchemaChange], pg_major: int) -> dict[str, int]:
    """Count rows relevant to the given (not yet applied) changes.  Only counts are collected; no row data leaves the sandbox."""
    facts: dict[str, int] = {}
    for ch in changes:
        if not ch.table:
            continue
        sch, tbl = ch.schema_name, ch.table
        tkey = f"row_count:{sch}.{tbl}"
        if tkey not in facts:
            n = _count(conn, pgsql.SQL("SELECT count(*) FROM {}").format(_ident(sch, tbl)))
            if n is not None:
                facts[tkey] = n
        t = ch.change_type
        a = ch.after or {}
        if t == ChangeType.SET_NOT_NULL and ch.column:
            n = _count(conn, pgsql.SQL("SELECT count(*) FROM {} WHERE {} IS NULL").format(_ident(sch, tbl), pgsql.Identifier(ch.column)))
            if n is not None:
                facts[f"null_count:{ch.object_id}"] = n
        elif t in (ChangeType.ADD_CONSTRAINT, ChangeType.VALIDATE_CONSTRAINT):
            kind, cols = a.get("kind"), a.get("columns") or []
            if kind in ("UNIQUE", "PRIMARY KEY") and cols:
                n = _dup_count(conn, sch, tbl, cols, nulls_distinct=(kind == "UNIQUE"))
                if n is not None:
                    facts[f"duplicate_count:{ch.object_id}"] = n
            elif kind == "FOREIGN KEY" and cols and a.get("ref_table") and a.get("ref_columns"):
                n = _orphan_count(conn, sch, tbl, cols, a.get("ref_schema") or "public", a["ref_table"], a["ref_columns"])
                if n is not None:
                    facts[f"orphan_count:{ch.object_id}"] = n
            elif kind == "CHECK" and a.get("expression"):
                q = f"SELECT count(*) FROM {_qi(sch)}.{_qi(tbl)} WHERE NOT ({a['expression']})"
                if evaluate_statement(q).verdict == Verdict.ALLOW:  # the expression is untrusted text: run it through the policy first
                    n = _count(conn, pgsql.SQL(q))  # type: ignore[arg-type]
                    if n is not None:
                        facts[f"violation_count:{ch.object_id}"] = n
        elif t == ChangeType.ADD_INDEX and a.get("unique") and a.get("columns") and not a.get("predicate") and not a.get("expressions"):
            n = _dup_count(conn, sch, tbl, a["columns"], nulls_distinct=True)
            if n is not None:
                facts[f"duplicate_count:{ch.object_id}"] = n
        elif t == ChangeType.ALTER_COLUMN_TYPE and ch.column and pg_major >= 16 and not ch.detail.get("using"):
            n = _count(conn, pgsql.SQL("SELECT count(*) FROM {} WHERE {} IS NOT NULL AND NOT pg_input_is_valid({}::text, %s)").format(
                _ident(sch, tbl), pgsql.Identifier(ch.column), pgsql.Identifier(ch.column)), (ch.detail.get("new_type"),))
            if n is not None:
                facts[f"incompatible_count:{ch.object_id}"] = n
    return facts


def _qi(s: str) -> str:
    return '"' + s.replace('"', '""') + '"'


def _dup_count(conn, sch: str, tbl: str, cols: list[str], nulls_distinct: bool) -> int | None:
    cl = pgsql.SQL(", ").join(pgsql.Identifier(c) for c in cols)
    where = pgsql.SQL(" WHERE ") + pgsql.SQL(" AND ").join(pgsql.SQL("{} IS NOT NULL").format(pgsql.Identifier(c)) for c in cols) if nulls_distinct else pgsql.SQL("")
    q = pgsql.SQL("SELECT count(*) FROM (SELECT 1 FROM {}{} GROUP BY {} HAVING count(*) > 1) d").format(_ident(sch, tbl), where, cl)
    return _count(conn, q)


def _orphan_count(conn, sch: str, tbl: str, cols: list[str], rsch: str, rtbl: str, rcols: list[str]) -> int | None:
    if len(cols) != len(rcols):
        return None
    cond = pgsql.SQL(" AND ").join(pgsql.SQL("p.{} = c.{}").format(pgsql.Identifier(r), pgsql.Identifier(c)) for c, r in zip(cols, rcols, strict=True))
    notnull = pgsql.SQL(" AND ").join(pgsql.SQL("c.{} IS NOT NULL").format(pgsql.Identifier(c)) for c in cols)
    q = pgsql.SQL("SELECT count(*) FROM {} c WHERE {} AND NOT EXISTS (SELECT 1 FROM {} p WHERE {})").format(_ident(sch, tbl), notnull, _ident(rsch, rtbl), cond)
    return _count(conn, q)
