"""The demo repository itself: reproducible, isolated, honest (its Alembic migrations really run), and ground truth is not exposed to the agent."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "demo-repository"
EXPECTED_DIR = Path(__file__).parent / "expected"


def test_baseline_copies_are_identical():
    assert (DEMO / "schema" / "baseline.sql").read_text() == (ROOT / "tests" / "fixtures" / "baseline_schema.sql").read_text()


def test_ten_scenarios_each_with_a_migration():
    dirs = sorted(p for p in (DEMO / "scenarios").iterdir() if p.is_dir())
    assert [d.name.split("_")[0] for d in dirs] == [f"{i:02d}" for i in range(1, 11)]
    for d in dirs:
        assert any(f.suffix in (".sql", ".py") for f in d.iterdir()), d


def test_ground_truth_is_isolated():
    """Expected outcomes live outside the demo repository and nothing in the application package reads them."""
    assert EXPECTED_DIR.is_dir() and not any((DEMO).rglob("scenarios.json"))
    outcome_words = re.compile(r"\b(CRITICAL|HIGH|MEDIUM|SS-R\d{3}|EXECUTION_VERIFIED|expected outcome|sqlstate|42703|23502|23505|23503)\b", re.I)
    for f in (DEMO / "scenarios").rglob("*"):
        if f.is_file():
            assert not outcome_words.search(f.read_text()), f"{f} reveals an expected outcome"
    for f in (ROOT / "backend" / "app").rglob("*.py"):
        text = f.read_text()
        assert "end_to_end" not in text and "expected/scenarios" not in text, f"{f} must not read ground-truth fixtures"


def test_seed_data_is_synthetic_and_contains_the_documented_defects():
    seed = (DEMO / "seed" / "synthetic_data.sql").read_text()
    assert "SYNTHETIC" in seed and "NOT production data" in seed
    emails = re.findall(r"\('([^']+@[^']+)'", seed)
    assert emails and all(e.endswith("@example.test") for e in emails)
    assert len(emails) != len(set(emails)), "duplicate e-mails are required by scenario 8"
    assert "999" in seed and "1000" in seed, "orphan audit_log rows are required by scenario 7"


@pytest.mark.pg
def test_alembic_baseline_equals_baseline_sql_and_expand_scenario_really_runs(pg_cluster, tmp_path):
    """Runs the demo's own Alembic revisions (test environment only; SchemaSentinel's backend never executes Alembic code)."""
    from app.analysis.schema.diff import diff_schemas
    from app.analysis.schema.evolve import schema_from_sql
    from app.analysis.schema.inspector import inspect_connection

    work = tmp_path / "demo"
    shutil.copytree(DEMO / "migrations", work / "migrations", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(DEMO / "alembic.ini", work / "alembic.ini")
    name = "demo_alembic"
    with pg_cluster.connect("postgres", autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {name}")
        c.execute(f"CREATE DATABASE {name}")
    env = {**os.environ, "DEMO_DATABASE_URL": pg_cluster.sqlalchemy_url(name)}

    def alembic(*args: str) -> None:
        r = subprocess.run([sys.executable, "-m", "alembic", "-c", str(work / "alembic.ini"), *args], cwd=work, env=env, capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, r.stderr[-1500:]

    alembic("upgrade", "0001_baseline")
    conn = pg_cluster.connect(name, autocommit=True)
    try:
        actual = inspect_connection(conn)
        static, _pm, issues = schema_from_sql((DEMO / "schema" / "baseline.sql").read_text(), "baseline.sql")
        assert not issues
        diffs = [d for d in diff_schemas(static, actual) if d.object_id != "public.alembic_version"]  # Alembic's own bookkeeping table
        assert diffs == [], [(d.change_type.value, d.object_id) for d in diffs]
        # load the seed, then apply scenario 10 (expand + backfill) with Alembic itself
        conn.execute((DEMO / "seed" / "synthetic_data.sql").read_text())
    finally:
        conn.close()
    for f in (DEMO / "scenarios" / "10_expand_and_contract").glob("*.py"):
        shutil.copy(f, work / "migrations" / "versions" / f.name)
    alembic("upgrade", "head")
    conn = pg_cluster.connect(name, autocommit=True)
    try:
        assert conn.execute("SELECT count(*) FROM users WHERE email_address IS DISTINCT FROM email").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM users").fetchone()[0] == 12
    finally:
        conn.close()
