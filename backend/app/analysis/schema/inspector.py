"""PostgreSQL catalog inspection -> :class:`SchemaModel` (source = CATALOG).

Read-only: only ``pg_catalog`` SELECT statements are issued.
"""

from __future__ import annotations

import re

import psycopg
from psycopg.rows import dict_row

from app.analysis.schema.model import (
    ColumnModel,
    ConstraintModel,
    EnumModel,
    IndexModel,
    SchemaModel,
    SequenceModel,
    TableModel,
    ViewModel,
    normalize_expr,
    qname,
)

SYSTEM_SCHEMAS = ("pg_catalog", "information_schema")

_FK_ACTION = {"a": "NO ACTION", "r": "RESTRICT", "c": "CASCADE", "n": "SET NULL", "d": "SET DEFAULT"}


def _norm_type(t: str) -> str:
    t = t.replace('"', "")
    t = t.removeprefix("public.")
    if t.endswith("[]") and t[:-2].startswith("public."):
        t = t[7:]
    return t


def _scalar(conn, sql: str, params=None):
    return conn.execute(sql, params).fetchone()


def inspect_connection(conn: psycopg.Connection, schemas: list[str] | None = None) -> SchemaModel:
    """Inspect all non-system schemas (or the given ones) visible on ``conn`` (read-only catalog queries; the connection's row factory is restored)."""
    previous = conn.row_factory
    conn.row_factory = dict_row  # type: ignore[assignment]
    try:
        return _inspect(conn, schemas)
    finally:
        conn.row_factory = previous


def _inspect(conn: psycopg.Connection, schemas: list[str] | None) -> SchemaModel:
    cur = conn.cursor()
    sch_filter = "n.nspname = ANY(%(schemas)s)" if schemas else \
        "n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg\\_toast%%' AND n.nspname NOT LIKE 'pg\\_temp%%'"
    params = {"schemas": schemas}
    model = SchemaModel(source="CATALOG")
    model.server_version = cur.execute("SHOW server_version").fetchone()["server_version"]
    model.database = cur.execute("SELECT current_database() AS d").fetchone()["d"]

    tables = cur.execute(
        f"""SELECT c.oid AS oid, n.nspname AS schema, c.relname AS name
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('r','p') AND {sch_filter} ORDER BY n.nspname, c.relname""", params).fetchall()
    by_oid: dict[int, TableModel] = {}
    for t in tables:
        tm = TableModel(schema_name=t["schema"], name=t["name"])
        by_oid[t["oid"]] = tm
        model.tables[tm.qname] = tm
    oids = list(by_oid)
    attname: dict[tuple[int, int], str] = {}
    if oids:
        rows = cur.execute(
            """SELECT a.attrelid, a.attnum, a.attname, format_type(a.atttypid, a.atttypmod) AS type, a.attnotnull,
                      pg_get_expr(d.adbin, d.adrelid) AS default_expr, a.attidentity, a.attgenerated
               FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
               WHERE a.attnum > 0 AND NOT a.attisdropped AND a.attrelid = ANY(%s)
               ORDER BY a.attrelid, a.attnum""", (oids,)).fetchall()
        for r in rows:
            attname[(r["attrelid"], r["attnum"])] = r["attname"]
            generated = r["default_expr"] if r["attgenerated"] == "s" else None
            by_oid[r["attrelid"]].columns.append(ColumnModel(
                name=r["attname"], data_type=_norm_type(r["type"]), nullable=not r["attnotnull"],
                default=None if generated else r["default_expr"],
                identity={"a": "ALWAYS", "d": "BY DEFAULT"}.get(r["attidentity"]), generated_expr=generated))

        # constraints
        rows = cur.execute(
            """SELECT con.conrelid, con.conname, con.contype, con.convalidated, con.condeferrable, con.conkey, con.confkey,
                      con.confdeltype, con.confupdtype, rn.nspname AS ref_schema, rc.relname AS ref_table, con.confrelid,
                      pg_get_constraintdef(con.oid) AS def
               FROM pg_constraint con
               LEFT JOIN pg_class rc ON rc.oid = con.confrelid LEFT JOIN pg_namespace rn ON rn.oid = rc.relnamespace
               WHERE con.contype IN ('p','f','u','c') AND con.conrelid = ANY(%s) ORDER BY con.conrelid, con.conname""", (oids,)).fetchall()
        for r in rows:
            kind = {"p": "PRIMARY KEY", "f": "FOREIGN KEY", "u": "UNIQUE", "c": "CHECK"}[r["contype"]]
            cols = [attname.get((r["conrelid"], k), str(k)) for k in (r["conkey"] or [])]
            cm = ConstraintModel(name=r["conname"], kind=kind, columns=cols, validated=r["convalidated"], deferrable=r["condeferrable"])  # type: ignore[arg-type]
            if kind == "CHECK":
                d = re.sub(r"\s+NOT VALID\s*$", "", r["def"]).strip()
                m = re.match(r"^CHECK \((.*)\)$", d, re.DOTALL)
                cm.expression = normalize_expr(m.group(1) if m else d)
                # referenced columns for checks (best effort: column names occurring as words)
                cm.columns = [c.name for c in by_oid[r["conrelid"]].columns if re.search(rf"\b{re.escape(c.name)}\b", cm.expression or "")]
            if kind == "FOREIGN KEY":
                cm.ref_schema, cm.ref_table = r["ref_schema"], r["ref_table"]
                cm.ref_columns = [attname.get((r["confrelid"], k), str(k)) for k in (r["confkey"] or [])]
                cm.on_delete = _FK_ACTION.get(r["confdeltype"])
                cm.on_update = _FK_ACTION.get(r["confupdtype"])
            by_oid[r["conrelid"]].constraints.append(cm)

        # indexes
        rows = cur.execute(
            """SELECT i.indrelid, ic.relname AS name, i.indisunique, i.indisvalid, am.amname,
                      pg_get_expr(i.indpred, i.indrelid) AS predicate, i.indkey::int2[] AS indkey, i.indnkeyatts,
                      ARRAY(SELECT pg_get_indexdef(i.indexrelid, k, true) FROM generate_series(1, i.indnkeyatts) k ORDER BY k) AS keys,
                      EXISTS (SELECT 1 FROM pg_constraint c WHERE c.conindid = i.indexrelid AND c.contype IN ('p','u','x')) AS backed
               FROM pg_index i JOIN pg_class ic ON ic.oid = i.indexrelid JOIN pg_am am ON am.oid = ic.relam
               WHERE i.indrelid = ANY(%s) ORDER BY i.indrelid, ic.relname""", (oids,)).fetchall()
        for r in rows:
            plain = []
            for pos, attnum in enumerate((r["indkey"] or [])[: r["indnkeyatts"]]):
                if attnum != 0:
                    plain.append(attname.get((r["indrelid"], attnum), str(attnum)))
                else:  # expression key: record plain columns referenced by it
                    for c in by_oid[r["indrelid"]].columns:
                        if re.search(rf"\b{re.escape(c.name)}\b", r["keys"][pos]):
                            plain.append(c.name)
            by_oid[r["indrelid"]].indexes.append(IndexModel(
                name=r["name"], columns=plain, expressions=list(r["keys"]), unique=r["indisunique"], method=r["amname"],
                predicate=r["predicate"], constraint_backed=r["backed"], valid=r["indisvalid"]))

    # enums
    for r in cur.execute(
        f"""SELECT n.nspname AS schema, t.typname AS name, array_agg(e.enumlabel ORDER BY e.enumsortorder) AS labels
            FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid JOIN pg_namespace n ON n.oid = t.typnamespace
            WHERE {sch_filter} GROUP BY n.nspname, t.typname ORDER BY 1, 2""", params).fetchall():
        model.enums[qname(r["schema"], r["name"])] = EnumModel(schema_name=r["schema"], name=r["name"], values=list(r["labels"]))

    # sequences + ownership
    for r in cur.execute(
        f"""SELECT n.nspname AS schema, s.relname AS name, t.relname AS owner_table, a.attname AS owner_col
            FROM pg_class s JOIN pg_namespace n ON n.oid = s.relnamespace
            LEFT JOIN pg_depend d ON d.objid = s.oid AND d.classid = 'pg_class'::regclass AND d.refclassid = 'pg_class'::regclass
                 AND d.deptype IN ('a','i')
            LEFT JOIN pg_class t ON t.oid = d.refobjid
            LEFT JOIN pg_attribute a ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid
            WHERE s.relkind = 'S' AND {sch_filter} ORDER BY 1, 2""", params).fetchall():
        model.sequences[qname(r["schema"], r["name"])] = SequenceModel(
            schema_name=r["schema"], name=r["name"], owned_by=f"{r['owner_table']}.{r['owner_col']}" if r["owner_table"] else None)

    # views with *verified* column dependencies from pg_depend/pg_rewrite
    views = cur.execute(
        f"""SELECT n.nspname AS schema, c.relname AS name, c.oid AS oid, c.relkind, pg_get_viewdef(c.oid, true) AS def
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('v','m') AND {sch_filter} ORDER BY 1, 2""", params).fetchall()
    vmap: dict[int, ViewModel] = {}
    for v in views:
        vm = ViewModel(schema_name=v["schema"], name=v["name"], definition=v["def"], materialized=v["relkind"] == "m")
        vmap[v["oid"]] = vm
        model.views[qname(v["schema"], v["name"])] = vm
    if vmap:
        for r in cur.execute(
            """SELECT DISTINCT v.oid AS void, tn.nspname AS tschema, t.relname AS tname, a.attname AS col
               FROM pg_depend d JOIN pg_rewrite rw ON rw.oid = d.objid JOIN pg_class v ON v.oid = rw.ev_class
               JOIN pg_class t ON t.oid = d.refobjid JOIN pg_namespace tn ON tn.oid = t.relnamespace
               LEFT JOIN pg_attribute a ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid AND d.refobjsubid > 0
               WHERE d.classid = 'pg_rewrite'::regclass AND d.refclassid = 'pg_class'::regclass AND v.oid = ANY(%s) AND t.oid <> v.oid""",
            (list(vmap),)).fetchall():
            vm = vmap[r["void"]]
            tq = qname(r["tschema"], r["tname"])
            if tq not in vm.depends_on:
                vm.depends_on.append(tq)
            if r["col"]:
                vm.columns_used.append(f"{tq}.{r['col']}")
    return model


def inspect_dsn(dsn: str, schemas: list[str] | None = None) -> SchemaModel:
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("SET default_transaction_read_only = on")
        return inspect_connection(conn, schemas)
