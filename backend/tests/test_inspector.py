from __future__ import annotations

import pytest

from app.analysis.schema.diff import diff_schemas
from app.analysis.schema.inspector import inspect_connection

pytestmark = pytest.mark.pg


def _load(cluster, name, sql):
    with cluster.connect("postgres", autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{name}"')
        c.execute(f'CREATE DATABASE "{name}"')
    conn = cluster.connect(name, autocommit=True)
    for stmt in [s for s in sql.split(";\n") if s.strip()]:
        conn.execute(stmt)
    return conn


def test_catalog_matches_static_baseline(pg_cluster, baseline_sql, baseline_schema):
    conn = _load(pg_cluster, "insp_baseline", baseline_sql)
    try:
        actual = inspect_connection(conn)
    finally:
        conn.close()
    assert actual.source == "CATALOG" and actual.server_version.startswith("16")
    assert set(actual.tables) == set(baseline_schema.tables)
    # structural equality in both directions == no differences reported
    assert diff_schemas(baseline_schema, actual) == []
    assert diff_schemas(actual, baseline_schema) == []
    users = actual.tables["public.users"]
    assert [c.data_type for c in users.columns] == ["integer", "character varying(255)", "character varying(200)", "text",
                                                    "timestamp with time zone"]
    assert users.primary_key.name == "users_pkey"
    assert [i.name for i in users.indexes if not i.constraint_backed] == ["ix_users_email"]
    assert actual.enums["public.payment_method"].values == ["card", "bank_transfer", "wallet"]
    assert actual.sequences["public.users_id_seq"].owned_by == "users.id"
    fk = actual.tables["public.payments"].foreign_keys()[0]
    assert (fk.name, fk.ref_qname, fk.ref_columns, fk.on_delete) == ("payments_order_id_fkey", "public.orders", ["id"], "NO ACTION")


def test_catalog_views_and_check_constraints(pg_cluster):
    sql = """CREATE TABLE t (id serial PRIMARY KEY, a int NOT NULL CHECK (a > 0), b text, UNIQUE (a, b));
CREATE VIEW v AS SELECT a FROM t;
CREATE INDEX ix_expr ON t (lower(b)) WHERE a > 1;
ALTER TABLE t ADD CONSTRAINT fk_self FOREIGN KEY (a) REFERENCES t(id) NOT VALID"""
    conn = _load(pg_cluster, "insp_misc", sql)
    try:
        s = inspect_connection(conn)
    finally:
        conn.close()
    assert s.views["public.v"].columns_used == ["public.t.a"] and s.views["public.v"].depends_on == ["public.t"]
    t = s.tables["public.t"]
    chk = next(c for c in t.constraints if c.kind == "CHECK")
    assert chk.expression == "a > 0" and chk.columns == ["a"]
    assert next(c for c in t.constraints if c.name == "fk_self").validated is False
    ix = next(i for i in t.indexes if i.name == "ix_expr")
    assert ix.columns == ["b"] and ix.predicate and not ix.constraint_backed
