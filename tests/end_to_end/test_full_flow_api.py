"""The thirteen end-to-end steps of the specification, driven only through the public HTTP API (scenario 2: DROP COLUMN users.email)."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agents.config import AgentConfig
from app.core.settings import Settings
from app.database.init import init_db
from app.main import create_app

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "demo-repository"
EXPECTED = json.loads((Path(__file__).parent / "expected" / "scenarios.json").read_text())["scenarios"]["02_drop_column"]
API = "/api/v1"

pytestmark = pytest.mark.e2e


@pytest.fixture(scope="module")
def client(pg_cluster):
    name = "schemasentinel_e2e_flow"
    with pg_cluster.connect("postgres", autocommit=True) as a:
        a.execute(f"DROP DATABASE IF EXISTS {name}")
        a.execute(f"CREATE DATABASE {name}")
    url = pg_cluster.sqlalchemy_url(name)
    init_db(url)
    app = create_app(Settings(database_url=url, repo_roots_raw=str(DEMO)), agent_config=AgentConfig(agent_mode="deterministic", ollama_base_url="http://127.0.0.1:9"),
                     sandbox_cluster=pg_cluster)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def wait(client, job):
    t0 = time.time()
    while time.time() - t0 < 180:
        j = client.get(f"{API}/jobs/{job['id']}").json()
        if j["status"] not in ("QUEUED", "RUNNING"):
            return j
        time.sleep(0.1)
    raise AssertionError("job timed out")


def test_thirteen_step_flow(client):
    # 1-2. load the sample migration (from the repository) and the baseline schema
    r = client.post(f"{API}/analyses", json={"name": "e2e scenario 2", "repository_path": str(DEMO), "baseline_sql": (DEMO / "schema/baseline.sql").read_text(),
                                              "synthetic_sql": (DEMO / "seed/synthetic_data.sql").read_text(), "baseline_revision": "0001_baseline"})
    assert r.status_code == 201, r.text
    aid = r.json()["id"]
    r = client.post(f"{API}/analyses/{aid}/migrations", json={"repository_files": ["scenarios/02_drop_column/001_drop_email.sql"]})
    assert r.status_code == 201, r.text

    # 3. parse SQL
    assert client.post(f"{API}/analyses/{aid}/parse").status_code in (200, 202)
    stmts = client.get(f"{API}/analyses/{aid}/statements").json()["items"]
    assert len(stmts) == 1 and stmts[0]["support"] == "SUPPORTED" and "DROP COLUMN" in stmts[0]["sql"].upper()
    diff = client.get(f"{API}/analyses/{aid}/schema/diff").json()
    assert [c["change_type"] for c in diff["changes"]] == ["DROP_COLUMN"] and diff["changes"][0]["confidence"] == "EXACT"

    # 4-5. inspect application code and build the dependency graph
    j = wait(client, client.post(f"{API}/analyses/{aid}/dependencies").json())
    assert j["status"] == "SUCCEEDED", j
    g = client.get(f"{API}/analyses/{aid}/dependency-graph").json()
    assert g["layers"][0] == "database" and {"column:users.email"} <= {n["id"] for n in g["nodes"]}
    refs = client.get(f"{API}/analyses/{aid}/dependencies", params={"table": "users", "column": "email"}).json()
    assert {x["file"] for x in refs["items"]} >= {"app/repositories/user_repository.py", "app/repositories/order_repository.py", "app/models/base.py"}

    # 6. risk findings (static only at this point)
    ra = client.post(f"{API}/analyses/{aid}/risk-assessment")
    assert ra.status_code in (200, 202), ra.text
    if ra.status_code == 202:
        assert wait(client, ra.json())["status"] == "SUCCEEDED"
    fs = client.get(f"{API}/analyses/{aid}/findings").json()["items"]
    assert {"SS-R001", "SS-R010"} <= {f["rule_id"] for f in fs}
    assert all(f["verification_status"] != "EXECUTION_VERIFIED" for f in fs), "nothing has been executed yet"
    assert client.get(f"{API}/analyses/{aid}").json()["report_source"] == "static"

    # 7-9. create the isolated PostgreSQL sandbox, apply the migration, run compatibility checks
    j = wait(client, client.post(f"{API}/analyses/{aid}/compatibility-tests").json())
    assert j["status"] == "SUCCEEDED", j
    tests = client.get(f"{API}/analyses/{aid}/compatibility-tests").json()["items"]
    assert len(tests) == 1 and tests[0]["backend"] == "local" and tests[0]["data_provenance"] == "SYNTHETIC"
    detail = client.get(f"{API}/analyses/{aid}/compatibility-tests/{tests[0]['id']}", params={"kind": "QUERY"}).json()
    failing = {r["reference"].split(":")[0] for r in detail["results"]["items"]}
    assert {"app/repositories/user_repository.py", "app/repositories/order_repository.py"} <= failing
    assert all(r["sqlstate"] == "42703" for r in detail["results"]["items"])  # undefined_column, reported by PostgreSQL itself
    for path in EXPECTED["unbroken_files"]:
        assert path not in failing

    # 10. evidence validation: every finding carries evidence and the strongest ones are execution-verified
    fs = client.get(f"{API}/analyses/{aid}/findings").json()["items"]
    one = client.get(f"{API}/analyses/{aid}/findings/{fs[0]['finding_id']}").json()
    assert one["evidence"], "findings without evidence must not be reported"
    assert any(f["rule_id"] == "SS-R001" and f["verification_status"] == "EXECUTION_VERIFIED" for f in fs)

    # 11. full agent investigation -> report
    j = wait(client, client.post(f"{API}/analyses/{aid}/investigate", json={"mode": "deterministic"}).json())
    assert j["status"] == "SUCCEEDED" and j["result"]["overall_severity"] in EXPECTED["severity_in"], j
    ev = client.get(f"{API}/analyses/{aid}/events").json()["items"]
    assert [e["node"] for e in ev if e["type"] == "NODE"][0] == "input_validation" and any(e["type"] == "TOOL" for e in ev)

    # 12. the sandbox is gone
    last = client.get(f"{API}/analyses/{aid}/compatibility-tests").json()["items"][0]
    assert last["summary"]["cleanup"]["status"] == "CLEAN"

    # 13. retrieve the completed report (JSON and Markdown) and compare with the independent expectations
    rep = client.get(f"{API}/analyses/{aid}/report").json()
    assert rep["report_source"] == "agent"
    report = rep["report"]
    assert report["mode"]["mode"] == "deterministic" and "no language model" in report["mode"]["label"]
    assert report["overall"]["severity"] in EXPECTED["severity_in"]
    assert set(EXPECTED["rules"]) <= {f["rule_id"] for f in report["findings"]}
    assert [s["status"] for s in report["sandbox"]["statements"]] == [x[0] for x in EXPECTED["statements"]]
    md = client.get(f"{API}/analyses/{aid}/report", params={"format": "markdown"})
    assert md.headers["content-type"].startswith("text/markdown") and "DETERMINISTIC" in md.text and "SS-R001" in md.text
