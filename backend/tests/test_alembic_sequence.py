from __future__ import annotations

from app.analysis.parser.alembic_parser import parse_alembic_source
from app.analysis.parser.sequence import analyze_sequence, assign_implicit_parents
from app.analysis.parser.sql_parser import parse_sql_text
from app.analysis.schema.changes import ChangeType
from app.analysis.schema.evolve import evolve

ALEMBIC = '''
"""add things"""
import sqlalchemy as sa
from alembic import op

revision = "abc123"
down_revision = "000000"
TABLE = "users"

def upgrade():
    op.add_column(TABLE, sa.Column("nickname", sa.String(100), nullable=True))
    op.add_column("orders", sa.Column("status", sa.String(30), nullable=False, server_default="new"))
    op.alter_column("orders", "notes", type_=sa.String(50), existing_type=sa.Text(), nullable=False)
    op.create_index("ix_orders_created", "orders", ["created_at"], postgresql_concurrently=True)
    op.create_foreign_key("fk_a", "audit_log", "users", ["user_id"], ["id"], ondelete="CASCADE")
    op.execute("UPDATE users SET bio = '' WHERE bio IS NULL")
    op.alter_column("users", "email", new_column_name="email_address")
    op.drop_column("orders", "currency")
    for t in ["a", "b"]:
        op.drop_table(t)
    op.execute(f"DELETE FROM {TABLE} WHERE id > {compute()}")
    some_helper()

def downgrade():
    op.drop_column("users", "nickname")
'''


def test_alembic_translation(baseline_schema):
    pm = parse_alembic_source(ALEMBIC, "versions/abc123_x.py")
    assert (pm.identifier, pm.parent_identifier, pm.kind) == ("abc123", "000000", "alembic")
    sql = [s.sql for s in pm.statements if not s.unresolved]
    assert sql[0] == "ALTER TABLE users ADD COLUMN nickname VARCHAR(100)"
    assert "ALTER TABLE orders ADD COLUMN status VARCHAR(30) NOT NULL DEFAULT 'new'" in sql
    assert "ALTER TABLE orders ALTER COLUMN notes TYPE VARCHAR(50)" in sql
    assert "ALTER TABLE orders ALTER COLUMN notes SET NOT NULL" in sql
    assert "CREATE INDEX CONCURRENTLY ix_orders_created ON orders (created_at)" in sql
    # source references point at the python file/line, not at synthesized SQL
    first = pm.statements[0]
    assert first.migration_file == "versions/abc123_x.py" and first.line_start > 8 and "op.add_column" in (first.synthesized_from or "")
    # dynamic constructs are unresolved, not guessed (loop op, f-string with call, helper call)
    unresolved = [s for s in pm.statements if s.unresolved]
    assert len(unresolved) == 3
    assert any("loop" in (s.unsupported_reason or "") for s in unresolved)
    assert any("some_helper" in (s.unsupported_reason or "") for s in unresolved)
    assert all(s.support == "UNSUPPORTED" for s in unresolved)
    res = evolve(baseline_schema, [pm])
    types = [c.change_type for c in res.changes]
    assert ChangeType.RENAME_COLUMN in types and ChangeType.DROP_COLUMN in types and ChangeType.DATA_UPDATE in types
    assert not [i for i in res.issues]


def test_alembic_syntax_error_is_reported():
    pm = parse_alembic_source("def upgrade(:\n", "bad.py")
    assert pm.errors and not pm.statements


def test_alembic_create_table_and_enum():
    src = '''
revision = "r1"
down_revision = None
import sqlalchemy as sa
from alembic import op
def upgrade():
    op.create_table("coupons",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("code", sa.String(32), nullable=False, unique=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE")),
        sa.Column("kind", sa.Enum("a", "b", name="coupon_kind"), nullable=False),
        sa.UniqueConstraint("user_id", "code", name="uq_user_code"),
        sa.Index("ix_code", "code"),
    )
'''
    pm = parse_alembic_source(src, "r1.py")
    assert not pm.errors, pm.errors
    kinds = [s.kind for s in pm.statements]
    assert kinds == ["CREATE_TYPE", "CREATE_TABLE", "CREATE_INDEX"]
    from app.analysis.schema.model import SchemaModel
    res = evolve(SchemaModel(), [pm])
    t = res.proposed.tables["public.coupons"]
    assert t.column("id").data_type == "integer" and t.primary_key.columns == ["id"]
    assert res.issues and res.issues[0].code == "FK_TARGET_MISSING"  # users table absent from the empty baseline


def _m(i, parent=None, explicit=False):
    pm = parse_sql_text("SELECT 1;", filename=f"{i}.sql", migration_id=i)
    pm.parent_identifier, pm.metadata_explicit = parent, explicit
    return pm


def test_sequence_ok_implicit_chain():
    ms = [_m("a"), _m("b"), _m("c")]
    assign_implicit_parents(ms)
    rep = analyze_sequence(ms)
    assert rep.ok and ms[2].parent_identifier == "b" and ms[2].parent_inferred
    assert not [i for i in rep.issues if i.severity == "ERROR"]


def test_sequence_detects_all_problem_classes():
    ms = [_m("a", "root", True), _m("b", "a", True), _m("b", "zzz", True), _m("d", "e", True), _m("e", "d", True)]
    rep = analyze_sequence(ms)
    codes = {i.code for i in rep.issues}
    assert {"DUPLICATE_ID", "MISSING_PARENT", "CYCLE", "MISSING_PREDECESSOR_STATE"} <= codes
    assert not rep.ok


def test_sequence_wrong_order_is_reported_not_fixed():
    ms = [_m("b", "a", True), _m("a", None, True)]
    rep = analyze_sequence(ms)
    assert any(i.code == "ORDER_MISMATCH" for i in rep.issues)
    assert rep.suggested_order == ["a", "b"]
    assert rep.provided_order == ["b", "a"] and [m.identifier for m in ms] == ["b", "a"]  # input untouched


def test_sequence_branch_and_baseline_revision():
    ms = [_m("a", "base", True), _m("b", "a", True), _m("c", "a", True)]
    rep = analyze_sequence(ms, baseline_revision="base")
    assert any(i.code == "BRANCH" for i in rep.issues) and rep.ok
    rep2 = analyze_sequence(ms, baseline_revision="other")
    assert any(i.code == "MISSING_PARENT" for i in rep2.issues) and not rep2.ok
