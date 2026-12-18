from __future__ import annotations

import subprocess
import threading
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.agents import AgentConfig
from app.core.settings import Settings
from app.database.init import init_db
from app.main import create_app
from app.models import AgentEvent, Finding, Job

pytestmark = pytest.mark.pg
FIX = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
REPOS = FIX / "repos"
BASIC = REPOS / "basic"
BSQL = (FIX / "baseline_schema.sql").read_text()
DROP_EMAIL = "ALTER TABLE users DROP COLUMN email;\n"


def make_settings(url: str, **kw) -> Settings:
    return Settings(database_url=url, repo_roots_raw=str(REPOS), **kw)


@pytest.fixture(scope="module")
def db_url(pg_cluster):
    name = "schemasentinel_api_test"
    with pg_cluster.connect("postgres", autocommit=True) as a:
        a.execute(f"DROP DATABASE IF EXISTS {name}")
        a.execute(f"CREATE DATABASE {name}")
    url = pg_cluster.sqlalchemy_url(name)
    init_db(url)
    return url


@pytest.fixture(scope="module")
def client(db_url, pg_cluster):
    app = create_app(make_settings(db_url), agent_config=AgentConfig(agent_mode="deterministic", ollama_base_url="http://127.0.0.1:9"),
                     sandbox_cluster=pg_cluster)
    with TestClient(app, raise_server_exceptions=False) as c:
        c.app_ref = app
        yield c


def wait_job(client, job_id, timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = client.get(f"/api/v1/jobs/{job_id}").json()
        if j["status"] in ("SUCCEEDED", "FAILED", "TIMED_OUT"):
            return j
        time.sleep(0.15)
    raise AssertionError("job did not finish")


def new_analysis(client, **kw):
    body = {"name": "test " + uuid.uuid4().hex[:6], "baseline_sql": BSQL, "repository_path": str(BASIC), **kw}
    r = client.post("/api/v1/analyses", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def add_inline(client, aid, name="001_drop_email.sql", content=DROP_EMAIL):
    r = client.post(f"/api/v1/analyses/{aid}/migrations", json={"files": [{"filename": name, "content": content}]})
    assert r.status_code == 201, r.text
    return r.json()


# ------------------------------------------------------------------------------------------------------ health / docs
def test_health_and_dependencies(client):
    assert client.get("/api/v1/health").json()["status"] == "ok"
    d = client.get("/api/v1/health/dependencies").json()
    assert d["database"]["status"] == "ok" and d["database"]["migration_revision"] == "0002"
    assert d["sandbox_local_postgres"]["status"] == "ok" and d["llm"]["status"] == "unreachable"
    assert d["sandbox_docker"]["status"] in ("ok", "unavailable") and str(REPOS) in d["repository_roots"]


def test_llm_status_is_honest_and_has_no_secrets(client):
    r = client.get("/api/v1/llm/status").json()
    assert r["status"] == "unreachable" and r["reachable"] is False and r["pull_command"] == "ollama pull qwen3.5:4b"
    assert "password" not in str(r).lower() and "token" not in str(r).lower()
    assert r["configuration"]["max_investigation_rounds"] == 3


def test_openapi_lists_every_required_endpoint(client):
    paths = client.get("/openapi.json").json()["paths"]
    need = ["/api/v1/health", "/api/v1/health/dependencies", "/api/v1/analyses", "/api/v1/analyses/{analysis_id}", "/api/v1/analyses/{analysis_id}/migrations",
            "/api/v1/analyses/{analysis_id}/parse", "/api/v1/analyses/{analysis_id}/statements", "/api/v1/analyses/{analysis_id}/schema",
            "/api/v1/analyses/{analysis_id}/schema/diff", "/api/v1/analyses/{analysis_id}/dependencies", "/api/v1/analyses/{analysis_id}/risk-assessment",
            "/api/v1/analyses/{analysis_id}/findings", "/api/v1/analyses/{analysis_id}/compatibility-tests",
            "/api/v1/analyses/{analysis_id}/compatibility-tests/{test_id}", "/api/v1/analyses/{analysis_id}/investigate", "/api/v1/analyses/{analysis_id}/events",
            "/api/v1/analyses/{analysis_id}/report", "/api/v1/llm/status"]
    missing = [p for p in need if p not in paths]
    assert not missing, missing


# ------------------------------------------------------------------------------------------------------ full workflow
def test_full_manual_workflow(client):
    aid = new_analysis(client)
    add_inline(client, aid)
    p = client.post(f"/api/v1/analyses/{aid}/parse").json()
    assert p["migrations"] == 1 and p["statements"] == 1 and p["schema_changes"] >= 1 and p["sequence_ok"] is True
    st = client.get(f"/api/v1/analyses/{aid}/statements").json()
    assert st["total"] == 1 and st["items"][0]["kind"] == "ALTER_TABLE" and st["items"][0]["line_start"] == 1
    diff = client.get(f"/api/v1/analyses/{aid}/schema/diff").json()
    assert any(c["change_type"] == "DROP_COLUMN" and c["object_id"].endswith("users.email") for c in diff["changes"])
    assert client.get(f"/api/v1/analyses/{aid}/schema/diff?change_type=ADD_TABLE").json()["changes"] == []
    sch = client.get(f"/api/v1/analyses/{aid}/schema").json()
    assert "public.users" in sch["baseline"]["model"]["tables"] and sch["proposed"]["source"] == "STATIC_SIMULATION"
    cols = [c["name"] for c in sch["proposed"]["model"]["tables"]["public.users"]["columns"]]
    assert "email" not in cols
    # dependencies run as a job
    r = client.post(f"/api/v1/analyses/{aid}/dependencies")
    assert r.status_code == 202
    j = wait_job(client, r.json()["id"])
    assert j["status"] == "SUCCEEDED" and j["result"]["dependencies"] > 0
    deps = client.get(f"/api/v1/analyses/{aid}/dependencies?table=users").json()
    assert deps["total"] > 0 and all(d["table"] == "users" for d in deps["items"])
    g = client.get(f"/api/v1/analyses/{aid}/dependency-graph?table=users").json()
    assert any(n["layer"] == "table" for n in g["nodes"]) and g["edges"] and g["layers"][0] == "database"
    # static risk
    ra = client.post(f"/api/v1/analyses/{aid}/risk-assessment").json()
    assert ra["overall_severity"] == "CRITICAL" and ra["findings"] >= 1
    f = client.get(f"/api/v1/analyses/{aid}/findings?severity=CRITICAL").json()
    assert f["total"] >= 1 and all(x["severity"] == "CRITICAL" for x in f["items"])
    top = f["items"][0]
    assert top["rule_id"] == "SS-R001" and top["evidence"] and top["source_locations"] and top["compatibility_status"] == "NOT_TESTED"
    one = client.get(f"/api/v1/analyses/{aid}/findings/{top['finding_id']}")
    assert one.status_code == 200 and one.json()["finding_id"] == top["finding_id"]
    rep = client.get(f"/api/v1/analyses/{aid}/report").json()
    assert rep["report_source"] == "static" and rep["report"]["mode"]["mode"] == "deterministic" and rep["report"]["sandbox"] is None
    # compatibility test in the sandbox
    r = client.post(f"/api/v1/analyses/{aid}/compatibility-tests")
    assert r.status_code == 202
    j = wait_job(client, r.json()["id"])
    assert j["status"] == "SUCCEEDED", j
    tests = client.get(f"/api/v1/analyses/{aid}/compatibility-tests").json()["items"]
    assert len(tests) == 1 and tests[0]["status"] == "COMPLETED" and tests[0]["data_provenance"] == "NONE"
    t = client.get(f"/api/v1/analyses/{aid}/compatibility-tests/{tests[0]['id']}").json()
    kinds = {x["kind"] for x in t["results"]["items"]}
    assert "STATEMENT" in kinds and "QUERY" in kinds
    q = client.get(f"/api/v1/analyses/{aid}/compatibility-tests/{tests[0]['id']}?kind=QUERY").json()
    assert q["results"]["total"] >= 1 and all(x["sqlstate"] == "42703" for x in q["results"]["items"] if x["sqlstate"])
    inc = client.get(f"/api/v1/analyses/{aid}/findings?verification_status=EXECUTION_VERIFIED&compatibility_status=INCOMPATIBLE").json()
    assert inc["total"] >= 1
    after = client.get(f"/api/v1/analyses/{aid}/schema?which=sandbox_after").json()
    assert after["sandbox_after"]["source"] == "DATABASE"
    md = client.get(f"/api/v1/analyses/{aid}/report?format=markdown")
    assert md.status_code == 200 and md.headers["content-type"].startswith("text/markdown") and "Sandbox execution" in md.text
    a = client.get(f"/api/v1/analyses/{aid}").json()
    assert a["status"] == "TESTED" and a["stages"]["compatibility_tested"] is True and a["finding_counts"]["CRITICAL"] >= 1
    assert client.delete(f"/api/v1/analyses/{aid}").status_code == 204
    assert client.get(f"/api/v1/analyses/{aid}").status_code == 404


def test_investigate_deterministic_records_events_and_report(client):
    aid = new_analysis(client)
    add_inline(client, aid)
    r = client.post(f"/api/v1/analyses/{aid}/investigate", json={"mode": "deterministic"})
    assert r.status_code == 202
    j = wait_job(client, r.json()["id"])
    assert j["status"] == "SUCCEEDED" and j["result"]["mode"] == "deterministic" and j["result"]["overall_severity"] == "CRITICAL"
    ev = client.get(f"/api/v1/analyses/{aid}/events?limit=500").json()
    types = {e["type"] for e in ev["items"]}
    assert {"NODE", "TOOL"} <= types
    nodes = [e["node"] for e in ev["items"] if e["type"] == "NODE"]
    assert nodes[0] == "input_validation" and "report_generation" in nodes
    tools = [e["tool"] for e in ev["items"] if e["type"] == "TOOL"]
    assert "execute_isolated_migration_test" in tools
    follow = client.get(f"/api/v1/analyses/{aid}/events?after_seq={ev['next_after_seq']}").json()
    assert follow["items"] == []
    rep = client.get(f"/api/v1/analyses/{aid}/report").json()
    assert rep["report_source"] == "agent" and "DETERMINISTIC" in rep["report"]["mode"]["label"]
    assert client.get(f"/api/v1/analyses/{aid}").json()["status"] == "INVESTIGATED"
    assert client.get(f"/api/v1/analyses/{aid}/compatibility-tests").json()["items"]


def test_live_mode_without_model_fails_visibly_and_does_not_fall_back(client):
    aid = new_analysis(client)
    add_inline(client, aid)
    j = wait_job(client, client.post(f"/api/v1/analyses/{aid}/investigate", json={"mode": "live"}).json()["id"])
    assert j["status"] == "SUCCEEDED" and j["result"]["execution_status"] == "LLM_UNAVAILABLE" and j["result"]["mode"] == "live"
    a = client.get(f"/api/v1/analyses/{aid}").json()
    assert a["status"] == "FAILED" and "unavailable" in (a["error"] or "").lower() or "not reachable" in (a["error"] or "")
    rep = client.get(f"/api/v1/analyses/{aid}/report").json()["report"]
    assert "no other mode" in rep["mode"]["label"] and rep["findings"] == []
    assert client.get(f"/api/v1/analyses/{aid}/findings").json()["total"] == 0
    ev = client.get(f"/api/v1/analyses/{aid}/events?event_type=ERROR").json()["items"]
    assert ev and ev[0]["status"] == "LLM_UNAVAILABLE"


# ------------------------------------------------------------------------------------------------------ inputs
def test_multipart_uploads_in_order(client):
    aid = new_analysis(client)
    files = [("files", ("002_b.sql", b"ALTER TABLE users ADD COLUMN b int;", "text/plain")), ("files", ("001_a.sql", b"ALTER TABLE users ADD COLUMN a int;", "text/plain"))]
    r = client.post(f"/api/v1/analyses/{aid}/migrations", files=files)
    assert r.status_code == 201, r.text
    assert [(x["filename"], x["ordinal"]) for x in r.json()["added"]] == [("002_b.sql", 1), ("001_a.sql", 2)]  # order of upload is preserved, never re-sorted
    lst = client.get(f"/api/v1/analyses/{aid}/migrations").json()["items"]
    assert [m["filename"] for m in lst] == ["002_b.sql", "001_a.sql"]
    m = client.get(f"/api/v1/analyses/{aid}/migrations/{lst[0]['id']}").json()
    assert m["content"].startswith("ALTER TABLE")
    r = client.put(f"/api/v1/analyses/{aid}/baseline", files={"file": ("baseline.sql", BSQL.encode(), "text/plain")})
    assert r.status_code == 200 and client.get(f"/api/v1/analyses/{aid}").json()["stages"]["baseline"] is True


@pytest.mark.parametrize("name,data,status,code", [
    ("../evil.sql", b"select 1;", 400, "invalid_filename"),
    ("evil.exe", b"select 1;", 400, "unsupported_file_type"),
    ("bin.sql", b"\x00\x01\x02", 400, "binary_file"),
    ("latin.sql", b"select '\xe9';", 400, "invalid_encoding"),
])
def test_bad_uploads_rejected(client, name, data, status, code):
    aid = new_analysis(client)
    r = client.post(f"/api/v1/analyses/{aid}/migrations", files=[("files", (name, data, "text/plain"))])
    assert r.status_code == status and r.json()["error"]["code"] == code
    assert client.get(f"/api/v1/analyses/{aid}/migrations").json()["items"] == []


def test_oversized_and_duplicate_uploads(client):
    aid = new_analysis(client)
    r = client.post(f"/api/v1/analyses/{aid}/migrations", files=[("files", ("big.sql", b"-- " + b"x" * 2_100_000, "text/plain"))])
    assert r.status_code == 413 and r.json()["error"]["code"] == "file_too_large"
    add_inline(client, aid, "a.sql", "select 1;")
    r = client.post(f"/api/v1/analyses/{aid}/migrations", json={"files": [{"filename": "a.sql", "content": "select 2;"}]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "duplicate_migration"


def test_repository_path_must_be_inside_roots(client, tmp_path):
    r = client.post("/api/v1/analyses", json={"name": "x", "repository_path": str(tmp_path)})
    assert r.status_code == 400 and r.json()["error"]["code"] == "repository_not_allowed"
    r = client.post("/api/v1/analyses", json={"name": "x", "repository_path": "/etc"})
    assert r.status_code == 400
    r = client.post("/api/v1/analyses", json={"name": "x", "repository_path": str(REPOS / "nope")})
    assert r.json()["error"]["code"] == "invalid_repository"


def test_repository_files_selection_and_traversal(client):
    aid = new_analysis(client)
    cand = client.get("/api/v1/repositories/migration-candidates", params={"path": str(REPOS / "basic")}).json()
    assert isinstance(cand["files"], list)
    for bad in ("../../etc/passwd", "/etc/passwd", "app/../../../../etc/hostname", "C:/Windows/win.ini"):
        r = client.post(f"/api/v1/analyses/{aid}/migrations", json={"repository_files": [bad]})
        assert r.status_code == 400, (bad, r.text)
    sql_dir = REPOS / "sqltmp"
    sql_dir.mkdir(exist_ok=True)
    try:
        (sql_dir / "m1.sql").write_text("ALTER TABLE users ADD COLUMN z int;")
        aid2 = client.post("/api/v1/analyses", json={"name": "r", "repository_path": str(sql_dir), "baseline_sql": BSQL}).json()["id"]
        r = client.post(f"/api/v1/analyses/{aid2}/migrations", json={"repository_files": ["m1.sql"]})
        assert r.status_code == 201 and r.json()["added"][0]["source"] == "repository"
        (sql_dir / "link.sql").symlink_to("/etc/hostname")
        r = client.post(f"/api/v1/analyses/{aid2}/migrations", json={"repository_files": ["link.sql"]})
        assert r.status_code == 400  # symlink escaping the repository
    finally:
        for p in sql_dir.glob("*"):
            p.unlink()
        sql_dir.rmdir()


def _git(repo: Path, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.test", "-c", "user.name=t", "-c", "commit.gpgsign=false", *args], check=True,
                   capture_output=True)


@pytest.mark.skipif(subprocess.run(["which", "git"], capture_output=True).returncode != 0, reason="git not installed")
def test_git_diff_ingestion_and_hostile_repository_config(client):
    repo = REPOS / "gitrepo"
    if repo.exists():
        subprocess.run(["rm", "-rf", str(repo)], check=True)
    repo.mkdir()
    try:
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "README.md").write_text("x")
        _git(repo, "add", "."); _git(repo, "commit", "-qm", "one")
        (repo / "migrations").mkdir()
        (repo / "migrations" / "001_x.sql").write_text("ALTER TABLE users ADD COLUMN gitcol int;")
        (repo / "notes.txt").write_text("ignored")
        _git(repo, "add", "."); _git(repo, "commit", "-qm", "two")
        marker = repo / "PWNED"
        cfg = repo / ".git" / "config"
        cfg.write_text(cfg.read_text() + f"\n[core]\n\tfsmonitor = touch {marker}\n[diff]\n\texternal = touch {marker}\n")
        aid = client.post("/api/v1/analyses", json={"name": "g", "repository_path": str(repo), "baseline_sql": BSQL}).json()["id"]
        for bad in ("--output=/tmp/x", "HEAD..HEAD~1", "a b", "-x", "HEAD;ls", "$(id)", ""):
            r = client.post(f"/api/v1/analyses/{aid}/migrations", json={"git_diff": {"base_ref": bad or "x", "head_ref": "HEAD"}})
            assert r.status_code in (400, 422), (bad, r.text)
        r = client.post(f"/api/v1/analyses/{aid}/migrations", json={"git_diff": {"base_ref": "HEAD~1", "head_ref": "HEAD"}})
        assert r.status_code == 201, r.text
        assert [(m["filename"], m["source"]) for m in r.json()["added"]] == [("001_x.sql", "git_diff")]  # notes.txt is not a migration
        assert not marker.exists(), "repository-controlled git configuration was executed"
        r = client.post(f"/api/v1/analyses/{aid}/migrations", json={"git_diff": {"base_ref": "nope", "head_ref": "HEAD"}})
        assert r.status_code == 400 and r.json()["error"]["code"] == "git_error"
    finally:
        subprocess.run(["rm", "-rf", str(repo)], check=True)


def test_body_must_choose_exactly_one_input_method(client):
    aid = new_analysis(client)
    r = client.post(f"/api/v1/analyses/{aid}/migrations", json={})
    assert r.status_code == 400
    r = client.post(f"/api/v1/analyses/{aid}/migrations", json={"files": [{"filename": "a.sql", "content": "x"}], "repository_files": ["a.sql"]})
    assert r.status_code == 400


# ------------------------------------------------------------------------------------------------------ state invalidation
def test_changing_inputs_removes_stale_results(client):
    aid = new_analysis(client)
    add_inline(client, aid)
    client.post(f"/api/v1/analyses/{aid}/parse")
    wait_job(client, client.post(f"/api/v1/analyses/{aid}/dependencies").json()["id"])
    client.post(f"/api/v1/analyses/{aid}/risk-assessment")
    assert client.get(f"/api/v1/analyses/{aid}/findings").json()["total"] > 0
    add_inline(client, aid, "002_more.sql", "ALTER TABLE users ADD COLUMN extra int;")
    assert client.get(f"/api/v1/analyses/{aid}/findings").json()["total"] == 0
    assert client.get(f"/api/v1/analyses/{aid}/report").status_code == 404
    assert client.get(f"/api/v1/analyses/{aid}/schema/diff").status_code == 409
    assert client.get(f"/api/v1/analyses/{aid}/dependencies").status_code == 200  # dependencies do not depend on migrations
    client.put(f"/api/v1/analyses/{aid}/baseline", json={"sql": BSQL})
    assert client.get(f"/api/v1/analyses/{aid}/dependencies").status_code == 409  # mapped against the old baseline: removed


def test_risk_assessment_without_dependencies_says_so(client):
    aid = new_analysis(client)
    add_inline(client, aid)
    client.post(f"/api/v1/analyses/{aid}/risk-assessment")
    rep = client.get(f"/api/v1/analyses/{aid}/report").json()["report"]
    assert any("No dependency analysis has been run" in n for n in rep["notes"])
    assert rep["application_dependencies"] is None


# ------------------------------------------------------------------------------------------------------ API behaviour
def test_pagination_and_validation_errors(client):
    for _ in range(3):
        new_analysis(client)
    page = client.get("/api/v1/analyses?limit=2&offset=0").json()
    assert page["limit"] == 2 and len(page["items"]) == 2 and page["total"] >= 3
    assert client.get("/api/v1/analyses?limit=100000").json()["limit"] == 200
    r = client.get("/api/v1/analyses?limit=0")
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    aid = new_analysis(client)
    r = client.get(f"/api/v1/analyses/{aid}/findings?severity=<script>alert(1)</script>")
    assert r.status_code == 422 and "<script>" not in r.text  # input values are not echoed
    assert client.get("/api/v1/analyses/not-a-uuid").status_code == 422
    assert client.get(f"/api/v1/analyses/{uuid.uuid4()}").json()["error"]["code"] == "not_found"
    r = client.post("/api/v1/analyses", json={"name": "x", "unknown_field": 1})
    assert r.status_code == 422


def test_internal_errors_do_not_leak(client, monkeypatch):
    from app.services import analysis as svc

    def boom(*a, **k):
        raise RuntimeError("secret-connection-string password=hunter2")
    monkeypatch.setattr(svc, "stage_parse", boom)
    aid = new_analysis(client)
    r = client.post(f"/api/v1/analyses/{aid}/parse")
    assert r.status_code == 500 and r.json()["error"]["code"] == "internal_error"
    assert "hunter2" not in r.text and "Traceback" not in r.text and "RuntimeError" not in r.text
    assert r.headers["x-request-id"]


def test_job_failures_are_safe_and_persisted(client, monkeypatch):
    from app.services import analysis as svc

    def boom(*a, **k):
        raise RuntimeError("password=hunter2 /home/secret/path")
    monkeypatch.setattr(svc, "stage_dependencies", boom)
    aid = new_analysis(client)
    j = wait_job(client, client.post(f"/api/v1/analyses/{aid}/dependencies").json()["id"])
    assert j["status"] == "FAILED" and "hunter2" not in (j["error"] or "") and "internal error" in j["error"]
    assert client.get(f"/api/v1/analyses/{aid}").json()["error"] == j["error"]


def test_one_active_job_per_analysis_and_queue_limit(client, db_url, pg_cluster):
    aid = new_analysis(client)
    gate = threading.Event()
    mgr = client.app_ref.state.jobs
    with client.app_ref.state.session_factory() as db:
        from app.models import Analysis
        a = db.get(Analysis, uuid.UUID(aid))
        mgr.submit(db, a, "dependencies", {}, lambda d, an, j: (gate.wait(30), {})[1])
    r = client.post(f"/api/v1/analyses/{aid}/dependencies")
    assert r.status_code == 409 and r.json()["error"]["code"] == "job_in_progress"
    assert client.delete(f"/api/v1/analyses/{aid}").status_code == 409
    gate.set()
    jobs = client.get(f"/api/v1/analyses/{aid}/jobs").json()["items"]
    wait_job(client, jobs[0]["id"])
    # queue limit
    app2 = create_app(make_settings(db_url, job_queue_max=0), agent_config=AgentConfig(agent_mode="deterministic"))
    with TestClient(app2) as c2:
        a2 = new_analysis(c2)
        r = c2.post(f"/api/v1/analyses/{a2}/dependencies")
        assert r.status_code == 429 and r.json()["error"]["code"] == "queue_full"


def test_interrupted_jobs_are_marked_failed_on_startup(db_url):
    eng = create_engine(db_url)
    with Session(eng) as db:
        from app.models import Analysis
        a = Analysis(name="orphan")
        db.add(a); db.flush()
        j = Job(analysis_id=a.id, kind="investigate", status="RUNNING")
        db.add(j); db.commit()
        jid = j.id
    with TestClient(create_app(make_settings(db_url), agent_config=AgentConfig(agent_mode="deterministic"))) as c:
        r = c.get(f"/api/v1/jobs/{jid}").json()
        assert r["status"] == "FAILED" and "restart" in r["error"]


def test_cors_only_for_configured_origins(client):
    ok = client.options("/api/v1/health", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"
    bad = client.options("/api/v1/health", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in bad.headers


def test_persisted_rows_cover_the_data_model(client, db_url):
    aid = new_analysis(client)
    add_inline(client, aid)
    wait_job(client, client.post(f"/api/v1/analyses/{aid}/investigate", json={"mode": "deterministic"}).json()["id"])
    eng = create_engine(db_url)
    with eng.connect() as c:
        def n(t):
            return c.execute(text(f"select count(*) from {t} where analysis_id = :a"), {"a": uuid.UUID(aid)}).scalar()
        for t in ("migrations", "migration_statements", "schemas", "schema_objects", "code_files", "code_dependencies", "findings", "evidence",
                  "compatibility_tests", "recommendations", "agent_events", "jobs"):
            assert n(t) > 0, t
        assert c.execute(text("select count(*) from test_results r join compatibility_tests t on t.id = r.test_id where t.analysis_id = :a"),
                         {"a": uuid.UUID(aid)}).scalar() > 0
        assert c.execute(text("select count(*) from evidence e join findings f on f.id = e.finding_pk where f.analysis_id = :a"), {"a": uuid.UUID(aid)}).scalar() > 0
    with Session(eng) as db:
        f = db.scalars(select(Finding).where(Finding.analysis_id == uuid.UUID(aid))).first()
        assert f.created_at.tzinfo is not None  # UTC timestamps
        assert db.scalars(select(AgentEvent).where(AgentEvent.analysis_id == uuid.UUID(aid))).first().ts.tzinfo is not None


# ------------------------------------------------------------------------------------------------------ built UI is served by the API
def test_frontend_static_serving(db_url, pg_cluster, tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>shell</html>")
    (dist / "assets" / "a.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("outside")
    app = create_app(make_settings(db_url, frontend_dist=str(dist)), agent_config=AgentConfig(agent_mode="deterministic"), sandbox_cluster=pg_cluster)
    with TestClient(app, raise_server_exceptions=False) as c:
        assert "shell" in c.get("/").text
        assert "shell" in c.get("/analyses/123/risk").text  # client-side route falls back to the shell
        assert c.get("/assets/a.js").text == "console.log(1)"
        assert c.get("/assets/missing.js").status_code == 404  # never answer a missing asset with HTML
        assert c.get("/api/v1/nope").status_code == 404 and c.get("/api/v1/nope").json()["error"]["code"] == "not_found"
        assert c.get("/api/v1/health").status_code == 200
        r = c.get("/..%2fsecret.txt")
        assert "outside" not in r.text
        r = c.get("/%2e%2e/secret.txt")
        assert "outside" not in r.text


def test_no_frontend_dir_means_no_catch_all(db_url, pg_cluster, tmp_path):
    app = create_app(make_settings(db_url, frontend_dist=str(tmp_path / "missing")), agent_config=AgentConfig(agent_mode="deterministic"), sandbox_cluster=pg_cluster)
    with TestClient(app, raise_server_exceptions=False) as c:
        assert c.get("/").status_code == 404


def test_env_file_reaches_agent_and_sandbox_settings(db_url, tmp_path, monkeypatch):
    """Values that only exist in `.env` (not in the process environment) must configure the agent too."""
    import os

    (tmp_path / ".env").write_text("AGENT_MODE=deterministic\nOLLAMA_MODEL=test-model:1b\nSS_MAX_INVESTIGATION_ROUNDS=2\n")
    monkeypatch.setattr(os, "environ", {**os.environ})
    for k in ("AGENT_MODE", "OLLAMA_MODEL", "SS_MAX_INVESTIGATION_ROUNDS"):
        os.environ.pop(k, None)
    monkeypatch.chdir(tmp_path)
    app = create_app(make_settings(db_url))
    cfg = app.state.ctx.agent_config
    assert (cfg.agent_mode, cfg.ollama_model, cfg.max_investigation_rounds) == ("deterministic", "test-model:1b", 2)
    os.environ["OLLAMA_MODEL"] = "from-process-env"          # a real environment variable always wins over the file
    from app.core.settings import load_env_file
    load_env_file()
    assert os.environ["OLLAMA_MODEL"] == "from-process-env"
