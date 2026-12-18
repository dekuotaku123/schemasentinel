from pathlib import Path

import pytest

from app.analysis.dependencies.graph import build_graph, impacted_functions
from app.analysis.dependencies.python_analyzer import analyze_repository
from app.analysis.dependencies.scanner import scan_repository
from app.analysis.schema.evolve import schema_from_sql

FIX = Path(__file__).resolve().parents[2] / "tests" / "fixtures"


@pytest.fixture(scope="module")
def schema():
    s = schema_from_sql((FIX / "baseline_schema.sql").read_text(), "baseline.sql")
    return getattr(s, "schema", s)


@pytest.fixture(scope="module")
def basic(schema):
    return analyze_repository(scan_repository(FIX / "repos" / "basic"), schema)


@pytest.fixture(scope="module")
def dynamic(schema):
    return analyze_repository(scan_repository(FIX / "repos" / "dynamic"), schema)


def deps(a, function=None, table=None, src=None):
    return [d for d in a.dependencies if d.operation not in ("MODEL_DEFINITION", "FOREIGN_KEY")
            and (function is None or d.function == function) and (table is None or d.table == table)
            and (src is None or d.query_source == src)]


def test_models_extracted(basic):
    m = {x.class_name: x for x in basic.models}
    assert set(m) == {"User", "Order"}
    assert m["User"].table == "users"
    cols = {c.column: c for c in m["User"].columns}
    assert set(cols) == {"id", "email", "full_name", "bio", "created_at"}  # created_at comes from the mixin
    assert cols["email"].nullable is False and cols["email"].data_type == "character varying(255)"
    assert cols["full_name"].nullable is True  # Optional[...]
    assert cols["created_at"].data_type == "timestamp with time zone"
    orders = {c.column: c for c in m["Order"].columns}
    assert orders["user_id"].foreign_key == "users.id"
    assert orders["total"].data_type == "numeric(12,2)"
    assert m["User"].indexes[0]["columns"] == ["email"]


def test_text_constant_resolved_with_columns_and_line(basic):
    d = deps(basic, "UserRepository.get_by_email")
    assert len(d) == 1
    assert d[0].table == "users" and d[0].columns == ["email", "full_name", "id"]
    assert d[0].query_source == "SQLALCHEMY_TEXT" and d[0].line == 13
    assert d[0].file.endswith("user_repository.py")
    assert d[0].sql and d[0].sql.startswith("SELECT id")


def test_join_sql_tables_and_columns(basic):
    d = {x.table: x for x in deps(basic, "UserRepository.order_totals")}
    assert d["orders"].columns == ["id", "notes", "total", "user_id"]
    assert d["users"].columns == ["email", "id"]


def test_orm_operations(basic):
    assert any(d.operation == "UPDATE" and d.columns == ["full_name"] for d in deps(basic, "UserRepository.rename"))
    ins = deps(basic, "UserRepository.create")
    assert ins and ins[0].operation == "INSERT" and ins[0].columns == ["email", "full_name"]
    sel = [d for d in deps(basic, "UserRepository.list_emails")]
    assert {c for d in sel for c in d.columns} == {"email", "full_name"}
    get = deps(basic, "UserRepository.find_user")
    assert get[0].star and get[0].columns == ["*"]


def test_instance_attribute_inference_is_marked_inferred(basic):
    d = deps(basic, "UserService.describe")
    assert {c for x in d for c in x.columns} == {"email", "full_name"}
    assert all(x.confidence == "INFERRED" for x in d)


def test_dynamic_sql_is_not_guessed(basic):
    t = deps(basic, "UserRepository.search_table")
    assert len(t) == 1 and t[0].confidence == "UNRESOLVED" and t[0].table is None
    f = deps(basic, "UserRepository.search_dynamic")
    assert f and f[0].resolution == "PARTIAL" and f[0].confidence != "DIRECT" and f[0].sql is None


def test_call_graph_and_impact(basic):
    edges = {(e.caller.split("::")[1], e.callee.split("::")[1]) for e in basic.call_edges}
    assert ("UserService.describe", "UserRepository.find_user") in edges
    assert ("UserService.welcome", "UserService.describe") in edges
    assert ("top_level_report", "UserService.welcome") in edges
    email = [d for d in basic.dependencies if d.table == "users" and "email" in d.columns and d.operation != "MODEL_DEFINITION"]
    imp = {i.qualname: i.distance for i in impacted_functions(basic, email)}
    assert imp["UserRepository.get_by_email"] == 0
    assert imp["UserService.describe"] == 0
    assert imp["UserService.welcome"] == 1 and imp["top_level_report"] == 2


def test_graph_nodes(basic):
    g = build_graph(basic)
    ids = {n.id for n in g.nodes}
    assert "table:public.users" in ids and "column:public.users.email" in ids
    assert any(e.kind == "calls" for e in g.edges)


def test_core_table_and_dynamic_repo(dynamic):
    m = {x.class_name: x for x in dynamic.models}
    assert m["accounts"].kind == "CORE_TABLE" and m["accounts"].table == "accounts"
    core = deps(dynamic, "by_handle", src="CORE_TABLE")
    assert {c for d in core for c in d.columns} == {"id", "handle"}
    raw = deps(dynamic, "raw_const")
    assert raw and raw[0].table == "accounts" and raw[0].columns == ["score"]  # f-string constant resolved statically
    built = deps(dynamic, "build_columns")
    assert built and built[0].confidence != "DIRECT"
    td = deps(dynamic, "totally_dynamic")
    assert td and td[0].confidence == "UNRESOLVED"


def test_syntax_error_file_is_reported_not_fatal(tmp_path, schema):
    (tmp_path / "ok.py").write_text("x = 1\n")
    (tmp_path / "bad.py").write_text("def broken(:\n")
    a = analyze_repository(scan_repository(tmp_path), schema)
    assert any("bad.py" in e for e in a.summary.parse_errors)
    assert any(f["path"] == "ok.py" and f["parse_status"] == "OK" for f in a.code_files)


def test_nothing_is_executed(tmp_path, schema):
    marker = tmp_path / "pwned.txt"
    (tmp_path / "evil.py").write_text(f"open({str(marker)!r}, 'w').write('x')\nraise SystemExit(1)\n")
    analyze_repository(scan_repository(tmp_path), schema)
    assert not marker.exists()


def test_statement_reassigned_from_itself_does_not_recurse(tmp_path, schema):
    """Regression for D14: ``query = query.where(...)`` used to recurse until RecursionError."""
    (tmp_path / "models.py").write_text(
        "from sqlalchemy import Column, Integer, String\n"
        "from sqlalchemy.orm import declarative_base\n"
        "Base = declarative_base()\n"
        "class User(Base):\n"
        "    __tablename__ = 'users'\n"
        "    id = Column(Integer, primary_key=True)\n"
        "    email = Column(String)\n"
    )
    (tmp_path / "repo.py").write_text(
        "from sqlalchemy import select\n"
        "from models import User\n"
        "def find(session, flag):\n"
        "    query = select(User)\n"
        "    query = query.where(User.email != None)\n"
        "    if flag:\n"
        "        query = query.where(User.id > 1)\n"
        "    return session.execute(query).all()\n"
        "def cyclic(session):\n"
        "    q = q.where(1)\n"
        "    return session.execute(q)\n"
    )
    a = analyze_repository(scan_repository(tmp_path), schema)
    assert not a.summary.parse_errors
    assert any(d.table == "users" and d.function == "find" for d in deps(a))
