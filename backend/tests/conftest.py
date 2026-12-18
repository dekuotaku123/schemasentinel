from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures"
DEMO = ROOT / "demo-repository"


@pytest.fixture(scope="session")
def baseline_sql() -> str:
    return (FIXTURES / "baseline_schema.sql").read_text()


@pytest.fixture(scope="session")
def baseline_schema(baseline_sql):
    from app.analysis.schema.evolve import schema_from_sql

    schema, pm, issues = schema_from_sql(baseline_sql, "baseline_schema.sql")
    assert not issues, issues
    assert not pm.errors, pm.errors
    return schema


def sql_fixture(name: str) -> str:
    return (FIXTURES / "sql" / name).read_text()


@pytest.fixture(scope="session")
def pg_cluster():
    """A throw-away local PostgreSQL cluster shared by the session (skipped if binaries are unavailable)."""
    from app.sandbox.cluster import LocalCluster, local_cluster_available

    ok, why = local_cluster_available()
    if not ok:
        pytest.skip(why)
    c = LocalCluster().start()
    yield c
    report = c.stop()
    assert report.status == "CLEAN", report
