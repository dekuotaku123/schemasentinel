"""Parser + static schema simulation tests for the 15 mandatory migration shapes."""
from __future__ import annotations

import pytest

from app.analysis.parser.sql_parser import parse_sql_text, split_statements
from app.analysis.schema.changes import ChangeType
from app.analysis.schema.evolve import evolve

from .conftest import sql_fixture

# fixture -> (statement kind, support, expected change types in order)
CASES = {
    "01_add_nullable_column.sql": ("ALTER_TABLE", "SUPPORTED", [ChangeType.ADD_COLUMN]),
    "02_add_not_null_column.sql": ("ALTER_TABLE", "SUPPORTED", [ChangeType.ADD_COLUMN]),
    "03_drop_column.sql": ("ALTER_TABLE", "SUPPORTED", [ChangeType.DROP_COLUMN]),
    "04_rename_column.sql": ("ALTER_TABLE", "SUPPORTED", [ChangeType.RENAME_COLUMN]),
    "05_change_type.sql": ("ALTER_TABLE", "SUPPORTED", [ChangeType.ALTER_COLUMN_TYPE]),
    "06_drop_table.sql": ("DROP_TABLE", "SUPPORTED", [ChangeType.DROP_TABLE]),
    "07_add_foreign_key.sql": ("ALTER_TABLE", "SUPPORTED", [ChangeType.ADD_CONSTRAINT]),
    "08_remove_foreign_key.sql": ("ALTER_TABLE", "SUPPORTED", [ChangeType.DROP_CONSTRAINT]),
    "09_add_unique_constraint.sql": ("ALTER_TABLE", "SUPPORTED", [ChangeType.ADD_CONSTRAINT]),
    "10_create_index.sql": ("CREATE_INDEX", "SUPPORTED", [ChangeType.ADD_INDEX]),
    "11_drop_index.sql": ("DROP_INDEX", "SUPPORTED", [ChangeType.DROP_INDEX]),
    "12_alter_enum.sql": ("ALTER_TYPE", "PARTIAL", [ChangeType.ENUM_ADD_VALUE]),
    "13_update_data.sql": ("UPDATE", "SUPPORTED", [ChangeType.DATA_UPDATE]),
    "14_delete_data.sql": ("DELETE", "SUPPORTED", [ChangeType.DATA_DELETE]),
    "15_create_table.sql": ("CREATE_TABLE", "SUPPORTED", [ChangeType.ADD_TABLE]),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_fixture_parses_and_applies(name, baseline_schema):
    kind, support, change_types = CASES[name]
    pm = parse_sql_text(sql_fixture(name), filename=name)
    assert pm.errors == []
    assert len(pm.statements) == 1
    st = pm.statements[0]
    assert (st.kind, st.support) == (kind, support)
    assert st.line_start == 1
    res = evolve(baseline_schema, [pm])
    assert res.issues == [], res.issues
    assert [c.change_type for c in res.changes] == change_types
    assert all(c.statement_index == 0 and c.migration_file == name for c in res.changes)


def test_add_not_null_column_details(baseline_schema):
    pm = parse_sql_text(sql_fixture("02_add_not_null_column.sql"), filename="m")
    res = evolve(baseline_schema, [pm])
    col = res.proposed.tables["public.orders"].column("status")
    assert col.data_type == "character varying(30)" and col.nullable is False and col.default is None
    ch = res.changes[0]
    assert ch.after == {"data_type": "character varying(30)", "nullable": False, "default": None}


def test_drop_column_removes_dependent_index(baseline_schema):
    pm = parse_sql_text(sql_fixture("03_drop_column.sql"), filename="m")
    res = evolve(baseline_schema, [pm])
    ch = res.changes[0]
    assert ch.detail["dropped_indexes"] == ["ix_users_email"]
    assert res.proposed.tables["public.users"].column("email") is None
    assert res.proposed.tables["public.users"].indexes == []
    # baseline must be untouched (deep copy semantics)
    assert baseline_schema.tables["public.users"].column("email") is not None


def test_rename_is_proven_rename_not_possible(baseline_schema):
    res = evolve(baseline_schema, [parse_sql_text(sql_fixture("04_rename_column.sql"), filename="m")])
    ch = res.changes[0]
    assert ch.change_type == ChangeType.RENAME_COLUMN and ch.confidence == "EXACT"
    assert ch.before == {"name": "email"} and ch.after == {"name": "email_address"}
    idx = res.proposed.tables["public.users"].indexes[0]
    assert idx.columns == ["email_address"]  # index follows the rename


def test_type_change_records_old_and_new(baseline_schema):
    res = evolve(baseline_schema, [parse_sql_text(sql_fixture("05_change_type.sql"), filename="m")])
    d = res.changes[0].detail
    assert d["old_type"] == "text" and d["new_type"] == "character varying(50)"


def test_drop_table_blocked_by_fk_is_reported_as_issue(baseline_schema):
    pm = parse_sql_text("DROP TABLE users;", filename="m")
    res = evolve(baseline_schema, [pm])
    assert any(i.code == "DEPENDENCY_BLOCKS" and "orders" in i.message for i in res.issues)


def test_drop_table_cascade_drops_dependent_fk(baseline_schema):
    res = evolve(baseline_schema, [parse_sql_text("DROP TABLE users CASCADE;", filename="m")])
    types = [c.change_type for c in res.changes]
    assert ChangeType.DROP_CONSTRAINT in types and ChangeType.DROP_TABLE in types
    assert res.proposed.tables["public.orders"].foreign_keys() == []


def test_unique_constraint_and_fk_names(baseline_schema):
    res = evolve(baseline_schema, [parse_sql_text(sql_fixture("09_add_unique_constraint.sql"), filename="m")])
    k = res.proposed.tables["public.users"].constraint("uq_users_email")
    assert k and k.kind == "UNIQUE" and k.columns == ["email"]
    pay = baseline_schema.tables["public.payments"]
    assert [c.name for c in pay.foreign_keys()] == ["payments_order_id_fkey"]  # auto-name matches PostgreSQL


def test_enum_add_value_position_and_idempotence(baseline_schema):
    sql = "ALTER TYPE payment_method ADD VALUE 'crypto' AFTER 'card'; ALTER TYPE payment_method ADD VALUE IF NOT EXISTS 'crypto';"
    res = evolve(baseline_schema, [parse_sql_text(sql, filename="m")])
    assert res.proposed.enums["public.payment_method"].values == ["card", "crypto", "bank_transfer", "wallet"]
    assert res.issues == []


def test_create_table_constraints(baseline_schema):
    res = evolve(baseline_schema, [parse_sql_text(sql_fixture("15_create_table.sql"), filename="m")])
    t = res.proposed.tables["public.coupons"]
    assert {c.kind for c in t.constraints} == {"PRIMARY KEY", "UNIQUE", "CHECK", "FOREIGN KEY"}
    fk = t.foreign_keys()[0]
    assert fk.ref_qname == "public.users" and fk.ref_columns == ["id"] and fk.on_delete == "SET NULL"
    assert t.column("id").data_type == "integer" and t.column("id").nullable is False
    assert "public.coupons_id_seq" in res.proposed.sequences


def test_missing_table_and_column_become_issues(baseline_schema):
    sql = "ALTER TABLE nope ADD COLUMN x int; ALTER TABLE users DROP COLUMN ghost; ALTER TABLE users DROP COLUMN IF EXISTS ghost;"
    res = evolve(baseline_schema, [parse_sql_text(sql, filename="m")])
    assert sorted(i.code for i in res.issues) == ["COLUMN_NOT_FOUND", "TABLE_NOT_FOUND"]


def test_multi_action_alter_and_state_chaining(baseline_schema):
    m1 = parse_sql_text("ALTER TABLE users ADD COLUMN a int, ADD COLUMN b int;", filename="m1")
    m2 = parse_sql_text("ALTER TABLE users RENAME COLUMN a TO a2; ALTER TABLE users DROP COLUMN b;", filename="m2")
    res = evolve(baseline_schema, [m1, m2])
    assert res.issues == []
    assert res.states_before["m2"].tables["public.users"].column("a") is not None  # m2 sees m1's result
    assert res.states_before["m1"].tables["public.users"].column("a") is None
    cols = [c.name for c in res.proposed.tables["public.users"].columns]
    assert "a2" in cols and "a" not in cols and "b" not in cols


def test_statement_locations_and_comments():
    sql = "-- header\n\nALTER TABLE users\n  ADD COLUMN x int; -- trailing\n/* block */ UPDATE users SET x = 1;\nDO $$ BEGIN PERFORM 1; PERFORM 2; END $$;\n"
    stmts, err = split_statements(sql)
    assert err is None and len(stmts) == 3
    assert (stmts[0].line_start, stmts[0].line_end) == (3, 4)
    assert stmts[1].line_start == 5 and stmts[1].text.startswith("UPDATE")
    assert "PERFORM 2" in stmts[2].text  # dollar-quoted body with semicolons stays in one statement
    assert any("header" in c for c in stmts[0].comments)


def test_unsupported_and_parse_error_are_explicit():
    pm = parse_sql_text("CREATE EXTENSION dblink; ALTER TABLE users ADD COLUMN; GRANT ALL ON users TO bob;", filename="m")
    kinds = [(s.kind, s.support) for s in pm.statements]
    assert kinds[0][1] == "UNSUPPORTED" and kinds[0][0].startswith("COMMAND:")
    assert kinds[1][1] in ("PARSE_ERROR", "UNSUPPORTED")
    assert pm.statements[0].unsupported_reason
    assert any(s.support in ("UNSUPPORTED", "PARSE_ERROR") for s in pm.statements)


def test_unterminated_quote_does_not_crash():
    pm = parse_sql_text("SELECT 'abc;\nALTER TABLE x ADD COLUMN y int;", filename="m")
    assert pm.errors  # tokenizer error surfaced


def test_possible_rename_is_never_proven(baseline_schema):
    from app.analysis.schema.diff import diff_schemas

    after = baseline_schema.deep_copy()
    t = after.tables["public.users"]
    t.column("email").name = "email_address"
    changes = diff_schemas(baseline_schema, after)
    kinds = {c.change_type for c in changes}
    assert ChangeType.POSSIBLE_RENAME_COLUMN in kinds and ChangeType.RENAME_COLUMN not in kinds
    pr = next(c for c in changes if c.change_type == ChangeType.POSSIBLE_RENAME_COLUMN)
    assert pr.confidence == "POSSIBLE" and pr.source == "SNAPSHOT_DIFF"


def test_snapshot_diff_matches_statement_changes(baseline_schema):
    from app.analysis.schema.diff import diff_schemas

    res = evolve(baseline_schema, [parse_sql_text(sql_fixture("02_add_not_null_column.sql"), filename="m")])
    d = diff_schemas(baseline_schema, res.proposed)
    assert [c.change_type for c in d] == [ChangeType.ADD_COLUMN]
    assert d[0].object_id == "public.orders.status"
