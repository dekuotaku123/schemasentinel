from __future__ import annotations

from pathlib import Path

import pytest

from app.analysis.schema.changes import ChangeType, SchemaChange
from app.analysis.schema.evolve import schema_from_sql
from app.pipeline import MigrationInput, run_static_analysis
from app.risk.engine import REQUIRED_RULE_IDS, RiskEngine, default_rules
from app.risk.models import Evidence, Finding, Severity
from app.risk.rules.base import Rule
from app.risk.scoring import overall_score, score_finding

FIX = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
BASIC = FIX / "repos" / "basic"


@pytest.fixture(scope="module")
def baseline():
    return schema_from_sql((FIX / "baseline_schema.sql").read_text())[0]


def run(baseline, sql, *, repo=BASIC, facts=None, pg=None, name="m1.sql"):
    return run_static_analysis(baseline, [MigrationInput(name, sql)], repo_root=repo, data_facts=facts, pg_major=pg)


def find(res, rule, obj_contains=""):
    return [f for f in res.report.findings if f.rule_id == rule and obj_contains in f.schema_object]


def sev(res, rule, obj=""):
    f = find(res, rule, obj)
    assert f, f"no {rule} finding; got {[(x.rule_id, x.schema_object) for x in res.report.findings]}"
    return f[0].severity


# expected outcomes were derived from the rule definitions in docs, independently of the implementation output
FIXTURE_EXPECTATIONS = {
    "01_add_nullable_column.sql": {"max": Severity.INFORMATIONAL, "rules": set()},
    "02_add_not_null_column.sql": {"max": Severity.HIGH, "rules": {"SS-R006"}},
    "03_drop_column.sql": {"max": Severity.CRITICAL, "rules": {"SS-R001", "SS-R010"}},
    "04_rename_column.sql": {"max": Severity.CRITICAL, "rules": {"SS-R003"}},
    "05_change_type.sql": {"max": Severity.HIGH, "rules": {"SS-R004"}},
    "06_drop_table.sql": {"max": Severity.HIGH, "rules": {"SS-R002", "SS-R010"}},
    "07_add_foreign_key.sql": {"max": Severity.MEDIUM, "rules": {"SS-R011"}},
    "08_remove_foreign_key.sql": {"max": Severity.MEDIUM, "rules": {"SS-R011"}},
    "09_add_unique_constraint.sql": {"max": Severity.MEDIUM, "rules": {"SS-R007"}},
    "10_create_index.sql": {"max": Severity.INFORMATIONAL, "rules": {"SS-R008"}},
    "11_drop_index.sql": {"max": Severity.MEDIUM, "rules": {"SS-R008"}},
    "12_alter_enum.sql": {"max": Severity.LOW, "rules": {"SS-R012"}},
    "13_update_data.sql": {"max": Severity.INFORMATIONAL, "rules": {"SS-R010"}},  # WHERE bio IS NULL only fills NULL cells: nothing is overwritten (was LOW before that refinement)
    "14_delete_data.sql": {"max": Severity.HIGH, "rules": {"SS-R010"}},
    "15_create_table.sql": {"max": Severity.INFORMATIONAL, "rules": set()},
}


@pytest.mark.parametrize("fname", sorted(FIXTURE_EXPECTATIONS))
def test_fixture_expectations(baseline, fname):
    res = run(baseline, (FIX / "sql" / fname).read_text(), name=fname)
    exp = FIXTURE_EXPECTATIONS[fname]
    rules = {f.rule_id for f in res.report.findings if f.severity not in (Severity.UNVERIFIED,) or f.rule_id != "SS-R015"}
    non_meta = {r for r in rules if r not in ("SS-R015", "SS-R014")}
    assert exp["rules"] <= rules, (fname, rules)
    assert non_meta <= exp["rules"] | {"SS-R009"}, (fname, non_meta)
    sevs = [f.severity for f in res.report.findings if f.rule_id != "SS-R015"]
    top = max(sevs, key=lambda s: s.rank) if sevs else Severity.INFORMATIONAL
    assert top == exp["max"], (fname, top)
    assert not res.report.rule_errors and not res.report.discarded


def test_all_required_rules_registered():
    ids = {r.rule_id for r in default_rules()}
    assert set(REQUIRED_RULE_IDS) <= ids
    assert len({r.rule_id for r in default_rules()}) == len(default_rules())


# --- SS-R001 -----------------------------------------------------------------------------------------------------
def test_r001_critical_with_evidence_and_locations(baseline):
    res = run(baseline, "ALTER TABLE users DROP COLUMN email;")
    f = find(res, "SS-R001")[0]
    assert f.severity == Severity.CRITICAL
    assert any(c.file.endswith("user_repository.py") and c.function == "UserRepository.get_by_email" for c in f.affected_code)
    assert {e.type for e in f.evidence} >= {"SQL_STATEMENT", "CODE_REFERENCE"}
    assert f.recommendation and not any("DROP" in s.upper() for s in f.recommendation.safer_sql)
    assert any(s.get("deferred") for s in f.recommendation.steps)  # destructive contract step is deferred, never executable advice
    assert f.affected_files and f.source_locations


def test_r001_orm_mapped_only_is_high(baseline):
    res = run(baseline, "ALTER TABLE orders DROP COLUMN currency;")
    assert sev(res, "SS-R001") == Severity.HIGH


def test_r001_no_references_is_low_without_dynamic_sql(tmp_path, baseline):
    (tmp_path / "app.py").write_text("x = 1\n")
    res = run(baseline, "ALTER TABLE audit_log DROP COLUMN action;", repo=tmp_path)
    assert sev(res, "SS-R001") == Severity.LOW


def test_r001_unresolved_dynamic_sql_is_unverified_not_low(baseline):
    res = run(baseline, "ALTER TABLE audit_log DROP COLUMN action;")  # basic repo has table-less dynamic SQL
    assert sev(res, "SS-R001") == Severity.UNVERIFIED


def test_r001_without_repo_is_unverified(baseline):
    res = run(baseline, "ALTER TABLE users DROP COLUMN email;", repo=None)
    f = find(res, "SS-R001")[0]
    assert f.severity == Severity.UNVERIFIED and f.verification_status == "UNVERIFIED" and f.unverified_conditions


# --- SS-R002 / SS-R003 -------------------------------------------------------------------------------------------
def test_r002_drop_table_with_models_critical(baseline):
    res = run(baseline, "DROP TABLE orders CASCADE;")
    f = find(res, "SS-R002")[0]
    assert f.severity == Severity.CRITICAL
    assert any("payments" in e.detail for e in f.evidence)  # FK dependent from baseline schema


def test_r003_rename_column_and_staged_plan(baseline):
    res = run(baseline, "ALTER TABLE users RENAME COLUMN email TO email_address;")
    f = find(res, "SS-R003")[0]
    assert f.severity == Severity.CRITICAL
    phases = [s["phase"] for s in f.recommendation.steps]
    assert phases[0] == "EXPAND" and "BACKFILL" in phases and phases[-1] == "CONTRACT"
    assert "ADD COLUMN email_address" in f.recommendation.safer_sql[0]


def test_r003_possible_rename_never_confirmed(baseline, tmp_path):
    (tmp_path / "app.py").write_text("x = 1\n")
    res = run(baseline, "SELECT 1;", repo=tmp_path)
    ctx = res.context
    ch = SchemaChange(change_type=ChangeType.POSSIBLE_RENAME_COLUMN, table="audit_log", column="action", object_id="public.audit_log.action",
                      before={"name": "action"}, after={"name": "event"}, source="SNAPSHOT_DIFF", confidence="POSSIBLE").finalize()
    ctx.changes = [ch]
    from app.risk.rules.removal import RenamedColumn
    f = RenamedColumn().evaluate(ctx)[0]
    assert f.verification_status == "INFERRED" and "possibly renamed" in f.description and f.severity.rank >= Severity.MEDIUM.rank


# --- SS-R004 -----------------------------------------------------------------------------------------------------
def test_r004_widening_low_narrowing_high_and_facts(baseline):
    assert sev(run(baseline, "ALTER TABLE users ALTER COLUMN email TYPE VARCHAR(300);"), "SS-R004") == Severity.LOW
    assert sev(run(baseline, "ALTER TABLE users ALTER COLUMN email TYPE VARCHAR(50);"), "SS-R004") in (Severity.HIGH, Severity.CRITICAL)
    res = run(baseline, "ALTER TABLE users ALTER COLUMN full_name TYPE VARCHAR(10);", facts={"incompatible_count:public.users.full_name": 4})
    assert sev(res, "SS-R004") == Severity.CRITICAL
    assert not find(run(baseline, "ALTER TABLE users ALTER COLUMN email TYPE VARCHAR(255);"), "SS-R004")  # no-op: not destructive


def test_r004_does_not_assume_conversion_is_destructive(baseline):
    res = run(baseline, "ALTER TABLE orders ALTER COLUMN total TYPE NUMERIC(14,2);")
    f = find(res, "SS-R004")
    assert not f or f[0].severity.rank <= Severity.MEDIUM.rank


# --- SS-R005 / SS-R006 -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("nulls,expected,ver", [(None, Severity.MEDIUM, "UNVERIFIED"), (0, Severity.LOW, "DATA_VERIFIED"), (7, Severity.CRITICAL, "DATA_VERIFIED")])
def test_r005_data_facts(baseline, nulls, expected, ver):
    facts = {"null_count:public.users.bio": nulls} if nulls is not None else None
    res = run(baseline, "ALTER TABLE users ALTER COLUMN bio SET NOT NULL;", repo=None, facts=facts)
    f = find(res, "SS-R005")[0]
    assert f.severity == expected and f.verification_status == ver
    assert f.recommendation and any("NOT VALID" in s for s in f.recommendation.safer_sql)


def test_r005_column_added_nullable_earlier_is_high(baseline):
    res = run(baseline, "ALTER TABLE users ADD COLUMN nick text;\nALTER TABLE users ALTER COLUMN nick SET NOT NULL;", repo=None)
    assert sev(res, "SS-R005") == Severity.HIGH


@pytest.mark.parametrize("rows,expected", [(None, Severity.HIGH), (0, Severity.LOW), (12, Severity.CRITICAL)])
def test_r006_required_column(baseline, rows, expected):
    facts = {"row_count:public.users": rows} if rows is not None else None
    res = run(baseline, "ALTER TABLE users ADD COLUMN account_status VARCHAR(20) NOT NULL;", repo=None, facts=facts)
    assert sev(res, "SS-R006") == expected


def test_r006_with_default_is_informational(baseline):
    res = run(baseline, "ALTER TABLE users ADD COLUMN s VARCHAR(20) NOT NULL DEFAULT 'a';", repo=None)
    assert sev(res, "SS-R006") == Severity.INFORMATIONAL
    assert not find(res, "SS-R009")  # constant default: no rewrite on PG11+


def test_r006_code_inserts_omitting_column_escalate(baseline):
    res = run(baseline, "ALTER TABLE users ADD COLUMN account_status VARCHAR(20) NOT NULL;", facts={"row_count:public.users": 0})
    f = find(res, "SS-R006")[0]
    assert f.severity == Severity.HIGH and any(c.function == "UserRepository.create" for c in f.affected_code)


# --- SS-R007 .. SS-R009 ------------------------------------------------------------------------------------------
def test_r007_unique_data_facts_and_not_valid(baseline):
    res = run(baseline, "ALTER TABLE users ADD CONSTRAINT uq_e UNIQUE (email);", repo=None, facts={"duplicate_count:public.users#constraint:uq_e": 3})
    assert sev(res, "SS-R007") == Severity.CRITICAL
    res = run(baseline, "ALTER TABLE orders ADD CONSTRAINT ck_t CHECK (total >= 0) NOT VALID;", repo=None)
    assert sev(res, "SS-R007") == Severity.LOW
    res = run(baseline, "ALTER TABLE users DROP CONSTRAINT users_pkey CASCADE;", repo=None)
    assert any(f.rule_id == "SS-R007" and f.severity == Severity.HIGH for f in res.report.findings)


def test_r008_index_rules(baseline):
    res = run(baseline, "CREATE INDEX ix_o ON orders (created_at);", repo=None)
    f = find(res, "SS-R008")[0]
    assert f.severity == Severity.MEDIUM and "SHARE lock" in f.description and "CONCURRENTLY" in f.recommendation.safer_sql[0]
    res = run(baseline, "CREATE INDEX ix_o ON orders (created_at);", repo=None, facts={"row_count:public.orders": 5_000_000})
    assert sev(res, "SS-R008") == Severity.HIGH
    res = run(baseline, "CREATE INDEX ix_dup ON users (email);", repo=None)
    assert sev(res, "SS-R008") == Severity.LOW and "duplicates" in find(res, "SS-R008")[0].description
    res = run(baseline, "CREATE INDEX CONCURRENTLY ix_o ON orders (created_at);", repo=None)
    assert sev(res, "SS-R008") == Severity.INFORMATIONAL


def test_r009_documented_rewrites_only(baseline):
    res = run(baseline, "ALTER TABLE users ALTER COLUMN bio SET NOT NULL;", repo=None)
    assert find(res, "SS-R009") and "scans the whole table" in find(res, "SS-R009")[0].description
    res = run(baseline, "ALTER TABLE users ADD COLUMN x uuid DEFAULT gen_random_uuid();", repo=None)
    assert find(res, "SS-R009") and "volatile" in find(res, "SS-R009")[0].description
    res = run(baseline, "ALTER TABLE users ADD COLUMN y integer DEFAULT 5;", repo=None, pg=16)
    assert not find(res, "SS-R009")
    res = run(baseline, "ALTER TABLE users ADD COLUMN y integer DEFAULT 5;", repo=None, pg=10)
    assert find(res, "SS-R009") and "Before PostgreSQL 11" in find(res, "SS-R009")[0].description
    res = run(baseline, "ALTER TABLE users ALTER COLUMN email TYPE VARCHAR(300);", repo=None)
    assert not find(res, "SS-R009")  # documented no-rewrite widening


def test_r009_validated_check_removes_scan_on_pg12():
    base_sql = (FIX / "baseline_schema.sql").read_text() + "\nALTER TABLE users ADD CONSTRAINT users_bio_nn CHECK (bio IS NOT NULL);\n"
    base = schema_from_sql(base_sql)[0]
    assert not find(run(base, "ALTER TABLE users ALTER COLUMN bio SET NOT NULL;", repo=None, pg=16), "SS-R009")
    # same migration on PostgreSQL 11: the skip-scan optimisation does not exist, so the scan is reported
    assert find(run(base, "ALTER TABLE users ALTER COLUMN bio SET NOT NULL;", repo=None, pg=11), "SS-R009")


# --- SS-R010 .. SS-R012 ------------------------------------------------------------------------------------------
def test_r010_data_operations(baseline):
    assert sev(run(baseline, "DELETE FROM audit_log;", repo=None), "SS-R010") == Severity.HIGH
    assert sev(run(baseline, "DELETE FROM audit_log WHERE id < 5;", repo=None), "SS-R010") == Severity.MEDIUM
    assert sev(run(baseline, "UPDATE users SET bio = '';", repo=None), "SS-R010") == Severity.MEDIUM
    assert sev(run(baseline, "UPDATE users SET bio = '' WHERE id = 1;", repo=None), "SS-R010") == Severity.LOW
    assert sev(run(baseline, "TRUNCATE audit_log;", repo=None), "SS-R010") == Severity.HIGH


def test_r011_foreign_key_checks(baseline):
    res = run(baseline, "ALTER TABLE audit_log ADD CONSTRAINT fk_x FOREIGN KEY (action) REFERENCES users (id);", repo=None)
    f = find(res, "SS-R011")[0]
    assert f.severity == Severity.CRITICAL and "incompatible" in f.description
    res = run(baseline, "ALTER TABLE audit_log ADD CONSTRAINT fk_x FOREIGN KEY (user_id) REFERENCES users (email);", repo=None)
    assert sev(res, "SS-R011") == Severity.CRITICAL  # target not unique
    res = run(baseline, "ALTER TABLE audit_log ADD CONSTRAINT fk_x FOREIGN KEY (user_id) REFERENCES users (id) NOT VALID;", repo=None)
    assert sev(res, "SS-R011") == Severity.LOW
    res = run(baseline, "ALTER TABLE audit_log ADD CONSTRAINT fk_x FOREIGN KEY (user_id) REFERENCES users (id);", repo=None, facts={"orphan_count:public.audit_log#constraint:fk_x": 9})
    assert sev(res, "SS-R011") == Severity.CRITICAL


def test_r012_enum(baseline):
    res = run(baseline, "ALTER TYPE payment_method ADD VALUE 'crypto';", repo=None)
    assert sev(res, "SS-R012") == Severity.LOW
    res = run(baseline, "ALTER TYPE payment_method RENAME VALUE 'card' TO 'credit_card';", repo=None)
    assert sev(res, "SS-R012") in (Severity.MEDIUM, Severity.HIGH)


# --- SS-R013 .. SS-R016 ------------------------------------------------------------------------------------------
def test_r013_sequence_issue_reported_and_not_reordered(baseline):
    a = MigrationInput("b.sql", "-- revision: b\n-- down_revision: a\nALTER TABLE users ADD COLUMN q int;")
    b = MigrationInput("a.sql", "-- revision: a\nALTER TABLE users ADD COLUMN p int;")
    res = run_static_analysis(baseline, [a, b])
    assert any(f.rule_id == "SS-R013" for f in res.report.findings)
    assert [m.identifier for m in res.migrations] == ["b", "a"]  # provided order preserved


def test_r014_unsupported_statement_is_unverified(baseline):
    res = run(baseline, "CREATE ROLE evil LOGIN;", repo=None)
    f = find(res, "SS-R014")[0]
    assert f.severity == Severity.UNVERIFIED and res.report.overall_severity == Severity.UNVERIFIED


def test_r016_missing_table_is_reported(baseline):
    res = run(baseline, "ALTER TABLE nope ADD COLUMN x int;", repo=None)
    assert sev(res, "SS-R016") == Severity.HIGH


# --- engine, evidence, scoring ------------------------------------------------------------------------------------
def test_rule_crash_is_isolated_and_reported(baseline):
    class Boom(Rule):
        rule_id, name, category = "SS-X", "boom", "TEST"
        def evaluate(self, ctx):
            raise RuntimeError("kaboom")
    res = run(baseline, "ALTER TABLE users DROP COLUMN email;", repo=None)
    rep = RiskEngine([Boom(), *default_rules()]).run(res.context)
    assert rep.rule_errors and rep.rule_errors[0]["rule_id"] == "SS-X"
    assert any(f.rule_id == "SS-R001" for f in rep.findings)  # other rules unaffected
    assert any(f.rule_id == "SS-X" and f.severity == Severity.UNVERIFIED for f in rep.findings)


def test_evidence_validator_discards_untraceable_findings(baseline):
    res = run(baseline, "ALTER TABLE users DROP COLUMN email;")
    ctx = res.context

    class Fake(Rule):
        rule_id, name, category = "SS-F", "fake", "TEST"
        def evaluate(self, c):
            return [Finding(rule_id="SS-F", rule_name="fake", severity=Severity.HIGH, risk_category="TEST", schema_object="x", description="d",
                            evidence=[Evidence(type="CODE_REFERENCE", reference="app/does_not_exist.py", line=3, statement="select 1"),
                                      Evidence(type="SQL_STATEMENT", reference="m1.sql", line=999, statement="DROP TABLE x")]).finalize()]
    rep = RiskEngine([Fake()]).run(ctx)
    assert not rep.findings and rep.discarded and rep.discarded[0]["rule_id"] == "SS-F"


def test_evidence_validator_marks_verified(baseline):
    res = run(baseline, "ALTER TABLE users DROP COLUMN email;")
    f = find(res, "SS-R001")[0]
    assert all(e.verification_result == "VERIFIED" for e in f.evidence if e.type in ("SQL_STATEMENT", "CODE_REFERENCE"))
    assert all(e.finding_id == f.finding_id and e.evidence_id.startswith("EV-") for e in f.evidence)


def test_scoring_is_separate_and_documented(baseline):
    res = run(baseline, "ALTER TABLE users DROP COLUMN email;")
    f = find(res, "SS-R001")[0]
    assert f.severity == Severity.CRITICAL and 70 <= f.score <= 100 and f.score_factors[0].name == "severity base"
    low = Finding(rule_id="SS-R", rule_name="r", severity=Severity.LOW, risk_category="c", schema_object="o", description="d").finalize()
    assert score_finding(low).score == 10 and overall_score([low]) == 10 and overall_score([]) == 0
    assert 0 <= res.report.overall_score <= 100


def test_findings_are_deterministic(baseline):
    sql = "ALTER TABLE users DROP COLUMN email;\nALTER TABLE orders ALTER COLUMN notes TYPE VARCHAR(50);"
    a = run(baseline, sql).report
    b = run(baseline, sql).report
    assert [(f.finding_id, f.severity, f.score) for f in a.findings] == [(f.finding_id, f.severity, f.score) for f in b.findings]


# ---------------------------------------------------------------------------------------------- UPDATE that only fills NULL cells
@pytest.mark.parametrize("sql, fills, severity", [
    ("UPDATE users SET bio = '' WHERE bio IS NULL;", True, Severity.INFORMATIONAL),
    ("UPDATE users SET bio = full_name WHERE bio IS NULL AND created_at IS NULL;", True, Severity.INFORMATIONAL),
    ("UPDATE users SET bio = '' WHERE (bio IS NULL);", True, Severity.INFORMATIONAL),
    ("UPDATE users SET bio = '' WHERE bio IS NULL OR full_name = 'x';", False, Severity.LOW),       # OR: may overwrite other rows
    ("UPDATE users SET bio = '' WHERE bio IS NULL AND id > 5;", False, Severity.LOW),               # extra predicate: not provably only NULL cells
    ("UPDATE users SET bio = '' WHERE bio IS NOT NULL;", False, Severity.LOW),                     # overwrites existing values
    ("UPDATE users SET bio = '', full_name = 'x' WHERE bio IS NULL;", False, Severity.LOW),        # full_name is written but not tested for NULL
    ("UPDATE users SET bio = '';", False, Severity.MEDIUM),                                         # no WHERE at all
])
def test_update_only_fills_nulls_is_decided_conservatively(baseline, sql, fills, severity):
    res = run(baseline, sql, repo=None)
    upd = [c for c in res.evolution.changes if c.change_type == ChangeType.DATA_UPDATE]
    assert len(upd) == 1 and bool(upd[0].detail.get("only_fills_nulls")) is fills
    f = find(res, "SS-R010")
    assert f and f[0].severity == severity
    if fills:
        assert "no stored data is lost" in f[0].description and "cannot be undone" not in f[0].description
    else:
        assert "cannot be undone" in f[0].description


def test_synthetic_row_counts_never_stand_in_for_production_table_size(baseline):
    """A CREATE INDEX on a table that has 14 *synthetic* rows must still say that the real size (and so the blocking time) is unknown."""
    sql = "CREATE INDEX ix_o ON orders (created_at);"
    facts = {"row_count:public.orders": 14}
    user = run_static_analysis(baseline, [MigrationInput("m1.sql", sql)], repo_root=None, data_facts=facts)
    f_user = [f for f in user.report.findings if f.rule_id == "SS-R008"][0]
    assert not f_user.unverified_conditions                          # user-provided baseline data: the count is trusted
    res = run_static_analysis(baseline, [MigrationInput("m1.sql", sql)], repo_root=None, data_facts=facts, options={"data_provenance": "SYNTHETIC"})
    f = [x for x in res.report.findings if x.rule_id == "SS-R008"][0]
    assert any("synthetic" in c and "unknown" in c for c in f.unverified_conditions)
    assert f.severity == Severity.MEDIUM                              # never escalated or cleared by synthetic volume
