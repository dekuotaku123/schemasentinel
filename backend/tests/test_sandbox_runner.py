from __future__ import annotations

import os
from pathlib import Path

import psycopg
import pytest

from app.analysis.schema.evolve import schema_from_sql
from app.pipeline import MigrationInput, run_static_analysis, run_with_sandbox
from app.risk.models import Severity
from app.sandbox.runner import SandboxOptions, SandboxRunner

pytestmark = pytest.mark.pg
FIX = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
BASIC = FIX / "repos" / "basic"
BSQL = (FIX / "baseline_schema.sql").read_text()

SYNTH = """
INSERT INTO users (email, full_name, bio, created_at) VALUES
  ('a@example.test', 'A', NULL, now()), ('b@example.test', 'B', 'hello', now()), ('a@example.test', 'A2', NULL, now());
INSERT INTO orders (user_id, total, currency, notes) VALUES (1, 10.00, 'USD', 'x'), (2, 5.50, 'EUR', NULL);
INSERT INTO audit_log (user_id, action) VALUES (1, 'login'), (999, 'ghost');
"""


def run(cluster, sql, *, repo=BASIC, synthetic=None, options=None, alembic=False, name=None):
    base = schema_from_sql(BSQL)[0]
    inputs = [MigrationInput(name or ("m.py" if alembic else "m.sql"), sql)]
    st = run_static_analysis(base, inputs, repo_root=repo)
    res = SandboxRunner(options, cluster=cluster).run(baseline_sql=BSQL, migrations=st.migrations, static_changes=st.evolution.changes,
                                                       static_proposed=st.evolution.proposed, repo=st.repo, synthetic_sql=synthetic)
    return st, res


def test_successful_migration_is_recorded_and_cleaned(pg_cluster):
    st, res = run(pg_cluster, "ALTER TABLE users ADD COLUMN nickname VARCHAR(100);")
    assert res.status == "COMPLETED" and res.executed and not res.failed
    assert res.schema_after.find_table("users").column("nickname") is not None
    assert res.schema_before.find_table("users").column("nickname") is None
    assert res.crosscheck_status == "MATCH"  # static simulation agrees with the real catalog
    assert res.cleanup.status == "CLEAN" and res.started_at <= res.finished_at and res.duration_ms > 0
    assert res.queries_introduced == [] and res.orm_introduced == []
    assert res.baseline["status"] == "OK"


def test_drop_column_breaks_app_queries_and_orm(pg_cluster):
    st, res = run(pg_cluster, "ALTER TABLE users DROP COLUMN email;")
    assert res.status == "COMPLETED"  # execution success != compatibility
    assert {q.sqlstate for q in res.queries_introduced} == {"42703"}
    assert {q.line for q in res.queries_introduced if q.function == "UserRepository.get_by_email"} == {13}
    assert any(o.code == "MISSING_COLUMN" and o.column == "email" and o.model == "User" for o in res.orm_introduced)
    assert any(i["code"] == "MISSING_COLUMN" and i["function"] == "UserRepository.list_emails" for i in res.structural_introduced)


def test_failures_and_unexecuted_statements_are_reported(pg_cluster):
    st, res = run(pg_cluster, "ALTER TABLE users ADD COLUMN a int;\nALTER TABLE nope ADD COLUMN b int;\nALTER TABLE users ADD COLUMN c int;")
    assert res.status == "FAILED"
    assert [s.status for s in res.statements] == ["EXECUTED", "FAILED", "SKIPPED_PRIOR_FAILURE"]
    assert res.statements[1].error["sqlstate"] == "42P01"
    assert res.crosscheck_status == "SKIPPED_INCOMPLETE_RUN"
    assert res.schema_after.find_table("users").column("c") is None


def test_dangerous_statements_are_not_executed(pg_cluster, tmp_path):
    marker = tmp_path / "pwned"
    sql = (f"COPY (SELECT 1) TO PROGRAM 'touch {marker}';\nALTER TABLE users ADD COLUMN after_block int;\n"
           "CREATE EXTENSION IF NOT EXISTS pgcrypto;")
    st, res = run(pg_cluster, sql, repo=None)
    assert not marker.exists()
    assert res.status == "INCOMPLETE"
    assert [s.status for s in res.statements][:2] == ["BLOCKED", "SKIPPED_PRIOR_UNEXECUTED"]
    assert res.statements[0].policy["category"] == "COPY" and "not executed" in res.statements[0].note
    assert res.schema_after.find_table("users").column("after_block") is None
    assert res.cleanup.status == "CLEAN"


def test_statement_timeout_and_connection_limits(pg_cluster):
    opts = SandboxOptions(statement_timeout_ms=400, hard_timeout_s=20)
    sql = "INSERT INTO audit_log (user_id, action) SELECT 1, 'x' FROM generate_series(1, 400000000);"
    st, res = run(pg_cluster, sql, repo=None, options=opts)
    assert res.status == "FAILED" and res.statements[0].error["sqlstate"] == "57014"  # query_canceled (statement_timeout)


def test_wall_clock_watchdog_stops_a_statement_that_outlives_the_timeouts(pg_cluster):
    """statement_timeout is far away (60 s) while the watchdog is 1 s: the watchdog is an independent second limit."""
    opts = SandboxOptions(statement_timeout_ms=60_000, hard_timeout_s=1.0)
    sql = "SELECT sum(x) FROM (SELECT generate_series(1, 4000000000) AS x) s;"
    st, res = run(pg_cluster, sql, repo=None, options=opts)
    assert res.status == "FAILED"
    err = res.statements[0].error
    assert "watchdog" in err["message"] and res.statements[0].duration_ms < 15_000
    assert res.schema_after is not None and res.cleanup.status == "CLEAN"  # a fresh session inspected the state afterwards


def test_migration_cannot_disable_timeouts(pg_cluster):
    """SET statement_timeout = 0 is not executed (manual review), so the following runaway statement is not executed either."""
    opts = SandboxOptions(statement_timeout_ms=60_000, hard_timeout_s=5.0)
    sql = "SET statement_timeout = 0;\nSELECT sum(x) FROM (SELECT generate_series(1, 4000000000) AS x) s;"
    st, res = run(pg_cluster, sql, repo=None, options=opts)
    assert [x.status for x in res.statements] == ["MANUAL_REVIEW", "SKIPPED_PRIOR_UNEXECUTED"]
    assert res.statements[0].policy["category"] == "SET" and res.cleanup.status == "CLEAN"


def test_runaway_temp_files_are_capped_by_the_cluster(pg_cluster):
    sql = "INSERT INTO audit_log (user_id, action) SELECT 1, 'x' FROM generate_series(1, 900000000);"
    st, res = run(pg_cluster, sql, repo=None, options=SandboxOptions(statement_timeout_ms=60_000, hard_timeout_s=30))
    assert res.status == "FAILED" and res.statements[0].error["sqlstate"] in ("53400", "57014")


def test_data_dependent_failure_uses_synthetic_provenance(pg_cluster):
    full = run_with_sandbox(BSQL, [MigrationInput("m.sql", "ALTER TABLE users ALTER COLUMN bio SET NOT NULL;")], repo_root=None, synthetic_sql=SYNTH, cluster=pg_cluster)
    assert full.sandbox.status == "FAILED" and full.sandbox.statements[0].error["sqlstate"] == "23502"
    assert full.sandbox.data_facts["null_count:public.users.bio"] == 2
    f = next(f for f in full.report.findings if f.rule_id == "SS-R005")
    assert f.severity == Severity.CRITICAL and f.verification_status == "SYNTHETIC_DATA_VERIFIED" and f.compatibility_status == "INCOMPATIBLE"
    assert any(e.type == "DATABASE_EXECUTION" and "23502" in e.detail and "synthetic" in e.detail for e in f.evidence)
    assert "NOT production data" in " ".join(e.detail + (e.reference or "") for e in f.evidence)


def test_unique_and_fk_facts_from_synthetic_data(pg_cluster):
    sql = ("ALTER TABLE users ADD CONSTRAINT uq_email UNIQUE (email);\n"
           "ALTER TABLE audit_log ADD CONSTRAINT fk_audit_user FOREIGN KEY (user_id) REFERENCES users (id);")
    full = run_with_sandbox(BSQL, [MigrationInput("m.sql", sql)], synthetic_sql=SYNTH, cluster=pg_cluster, sandbox_options=SandboxOptions(stop_on_failure=False))
    facts = full.sandbox.data_facts
    assert facts["duplicate_count:public.users#constraint:uq_email"] == 1
    assert facts["orphan_count:public.audit_log#constraint:fk_audit_user"] == 1
    sev = {f.rule_id: f.severity for f in full.report.findings}
    assert sev["SS-R007"] == Severity.CRITICAL and sev["SS-R011"] == Severity.CRITICAL


def test_without_synthetic_data_nothing_is_claimed_about_data(pg_cluster):
    full = run_with_sandbox(BSQL, [MigrationInput("m.sql", "ALTER TABLE users ALTER COLUMN bio SET NOT NULL;")], cluster=pg_cluster)
    assert full.sandbox.status == "COMPLETED"  # empty sandbox table: succeeds, but that says nothing about real data
    f = next(f for f in full.report.findings if f.rule_id == "SS-R005")
    assert f.severity == Severity.MEDIUM and f.verification_status == "UNVERIFIED" and f.unverified_conditions


def test_alembic_runs_in_one_transaction_and_rolls_back(pg_cluster):
    src = '''
revision = "r1"
down_revision = None
from alembic import op
import sqlalchemy as sa
def upgrade():
    op.add_column("users", sa.Column("tmp1", sa.Integer()))
    op.create_index("ix_tmp", "orders", ["created_at"], postgresql_concurrently=True)
'''
    st, res = run(pg_cluster, src, repo=None, alembic=True, name="r1_x.py")
    assert res.status == "FAILED"
    assert res.statements[1].error["sqlstate"] == "25001"  # CONCURRENTLY inside a transaction block: a real Alembic failure mode
    assert res.statements[0].status == "ROLLED_BACK"
    assert res.schema_after.find_table("users").column("tmp1") is None


def test_explicit_transaction_in_sql_file_rolls_back_on_failure(pg_cluster):
    sql = "BEGIN;\nALTER TABLE users ADD COLUMN keep_me int;\nALTER TABLE ghost ADD COLUMN x int;\nCOMMIT;"
    st, res = run(pg_cluster, sql, repo=None)
    assert res.status == "FAILED"
    assert res.schema_after.find_table("users").column("keep_me") is None
    assert any(s.status == "ROLLED_BACK" for s in res.statements)


def test_unresolved_alembic_operation_is_not_executed(pg_cluster):
    src = '''
revision = "r2"
down_revision = None
from alembic import op
def upgrade():
    for t in ["a", "b"]:
        op.drop_table(t)
'''
    st, res = run(pg_cluster, src, repo=None, alembic=True, name="r2_x.py")
    assert res.status == "INCOMPLETE" and res.statements[0].status == "SKIPPED_UNRESOLVED"


def test_baseline_statements_outside_policy_are_skipped_not_executed(pg_cluster):
    dump = BSQL + "\nALTER TABLE users OWNER TO postgres;\nSELECT pg_catalog.set_config('search_path', '', false);\nCOPY users TO PROGRAM 'id';\n"
    base = schema_from_sql(BSQL)[0]
    st = run_static_analysis(base, [MigrationInput("m.sql", "ALTER TABLE users ADD COLUMN z int;")])
    res = SandboxRunner(cluster=pg_cluster).run(baseline_sql=dump, migrations=st.migrations)
    assert res.baseline["status"] == "PARTIAL" and {s["category"] for s in res.baseline["skipped"]} >= {"ROLE_ADMIN", "SERVER_CONTROL", "COPY"}
    assert res.status == "COMPLETED"


def test_baseline_failure_stops_everything(pg_cluster):
    base = schema_from_sql(BSQL)[0]
    st = run_static_analysis(base, [MigrationInput("m.sql", "SELECT 1;")])
    res = SandboxRunner(cluster=pg_cluster).run(baseline_sql="CREATE TABLE t (a nosuchtype);", migrations=st.migrations)
    assert res.status == "BASELINE_FAILED" and not [s for s in res.statements if s.status == "EXECUTED"]


def test_role_is_least_privilege_independent_of_the_policy(pg_cluster):
    """Even if the policy were bypassed, PostgreSQL itself refuses the dangerous operations for the sandbox role."""
    runner = SandboxRunner()
    with pg_cluster.connect("postgres", autocommit=True) as admin:
        runner._provision(admin, "ss_privtest", "ss_privrole", "pw-privtest")
    try:
        with pg_cluster.connect("ss_privtest", user="ss_privrole", password="pw-privtest", autocommit=True) as c:
            row = c.execute("SELECT rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls FROM pg_roles WHERE rolname = current_user").fetchone()
            assert row == (False, False, False, False, False)
            for q in ["SELECT pg_read_file('/etc/passwd')", "COPY (SELECT 1) TO PROGRAM 'id'", "ALTER SYSTEM SET work_mem = '1MB'",
                      "SELECT * FROM pg_authid", "CREATE ROLE evil", "CREATE DATABASE evil"]:
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    c.execute(q)
            with pytest.raises(psycopg.Error):  # statement smuggling: extended protocol refuses multiple commands
                c.execute("SELECT 1; CREATE TABLE smuggled (a int)", prepare=True)
            assert c.execute("SELECT to_regclass('smuggled')").fetchone()[0] is None
        with pytest.raises(psycopg.Error):  # other databases are not reachable (CONNECT revoked from PUBLIC)
            pg_cluster.connect("postgres", user="ss_privrole", password="pw-privtest")
    finally:
        with pg_cluster.connect("postgres", autocommit=True) as admin:
            admin.execute("DROP DATABASE IF EXISTS ss_privtest")
            admin.execute("DROP ROLE IF EXISTS ss_privrole")


def test_application_sql_is_prepared_never_executed(pg_cluster):
    from app.analysis.dependencies.models import CodeDependency
    from app.sandbox.checks import validate_application_sql
    with pg_cluster.connect("postgres", autocommit=True) as admin:
        admin.execute("CREATE DATABASE ss_prep")
    try:
        with pg_cluster.connect("ss_prep", autocommit=True) as c:
            c.execute("CREATE TABLE victims (id int)")
            c.execute("INSERT INTO victims VALUES (1), (2)")
            dep = CodeDependency(file="x.py", line=1, operation="DELETE", table="victims", query_source="RAW_SQL", confidence="DIRECT",
                                 resolution="RESOLVED", sql="DELETE FROM victims WHERE id > :n", param_style="named").finalize()
            bad = CodeDependency(file="x.py", line=2, operation="SELECT", table="victims", query_source="RAW_SQL", confidence="DIRECT",
                                 resolution="RESOLVED", sql="SELECT nope FROM victims", param_style=None).finalize()
            danger = CodeDependency(file="x.py", line=3, operation="SELECT", table=None, query_source="RAW_SQL", confidence="DIRECT",
                                    resolution="RESOLVED", sql="SELECT pg_read_file('/etc/passwd')", param_style=None).finalize()
            out = {q.line: q for q in validate_application_sql(c, [dep, bad, danger])}
            assert out[1].status == "OK" and out[2].status == "INCOMPATIBLE" and out[2].sqlstate == "42703"
            assert out[3].status == "SKIPPED" and "policy" in out[3].reason
            assert c.execute("SELECT count(*) FROM victims").fetchone()[0] == 2  # the DELETE was only prepared
    finally:
        with pg_cluster.connect("postgres", autocommit=True) as admin:
            admin.execute("DROP DATABASE IF EXISTS ss_prep")


def test_full_pipeline_merges_sandbox_evidence_into_findings(pg_cluster):
    full = run_with_sandbox(BSQL, [MigrationInput("m.sql", "ALTER TABLE users DROP COLUMN email;")], repo_root=BASIC, cluster=pg_cluster)
    f = next(f for f in full.report.findings if f.rule_id == "SS-R001")
    assert f.severity == Severity.CRITICAL and f.compatibility_status == "INCOMPATIBLE" and f.verification_status == "EXECUTION_VERIFIED"
    types = {e.type for e in f.evidence}
    assert {"SQL_STATEMENT", "CODE_REFERENCE", "DATABASE_EXECUTION", "COMPATIBILITY_TEST"} <= types
    assert full.sandbox.cleanup.status == "CLEAN"
    assert not full.report.rule_errors


def test_blocked_statement_becomes_a_security_finding(pg_cluster):
    full = run_with_sandbox(BSQL, [MigrationInput("m.sql", "SELECT pg_read_file('/etc/passwd');")], cluster=pg_cluster)
    f = next(f for f in full.report.findings if f.rule_id == "SS-R019")
    assert f.severity == Severity.HIGH and f.risk_category == "SECURITY" and "NOT executed" in f.description


def test_own_cluster_is_destroyed(tmp_path):
    from app.sandbox.cluster import local_cluster_available
    ok, why = local_cluster_available()
    if not ok:
        pytest.skip(why)
    import tempfile
    work = Path(tempfile.mkdtemp(prefix="ss_test_", dir="/tmp"))
    work.chmod(0o755)  # the postgres OS user (used when running as root) must be able to traverse it
    os.environ["SS_SANDBOX_TMP"] = str(work)
    try:
        base = schema_from_sql(BSQL)[0]
        st = run_static_analysis(base, [MigrationInput("m.sql", "ALTER TABLE users ADD COLUMN q int;")])
        res = SandboxRunner().run(baseline_sql=BSQL, migrations=st.migrations)
        assert res.status == "COMPLETED" and res.cleanup.status == "CLEAN"
        assert not [p for p in work.iterdir() if p.name.startswith("ss_pg_")]
    finally:
        os.environ.pop("SS_SANDBOX_TMP", None)
        import shutil
        shutil.rmtree(work, ignore_errors=True)
