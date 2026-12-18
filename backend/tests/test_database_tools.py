from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect, text

from app.core.settings import Settings
from app.database import reset as reset_mod
from app.database.init import init_db
from app.database.seed import seed

pytestmark = pytest.mark.pg


def test_settings_have_no_default_credentials(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        Settings(database_url="mysql://x", _env_file=None)  # type: ignore[call-arg]


@pytest.mark.parametrize("url,ok", [
    ("postgresql+psycopg://u:p@127.0.0.1:5432/schemasentinel", True),
    ("postgresql+psycopg://u:p@localhost/schemasentinel_dev", True),
    ("postgresql+psycopg://u:p@db.prod.example.com/schemasentinel", False),
    ("postgresql+psycopg://u:p@127.0.0.1/production", False),
    ("postgresql+psycopg://u:p@127.0.0.1/postgres", False),
])
def test_reset_target_safeguards(url, ok):
    assert (reset_mod.check_target(url) is None) is ok


def test_reset_overrides_are_explicit():
    assert reset_mod.check_target("postgresql+psycopg://u:p@db.example.com/schemasentinel", allow_remote=True) is None
    assert reset_mod.check_target("postgresql+psycopg://u:p@127.0.0.1/other", allow_any_name=True) is None


def test_reset_cli_requires_confirmation(monkeypatch):
    from app.core.settings import get_settings

    get_settings.cache_clear()
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@127.0.0.1:1/schemasentinel")
    assert reset_mod.main([]) == 2
    get_settings.cache_clear()
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db.example.com/schemasentinel")
    get_settings.cache_clear()
    assert reset_mod.main(["--yes"]) == 3  # remote host refused before any connection is attempted
    get_settings.cache_clear()
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@127.0.0.1:1/important_data")
    assert reset_mod.main(["--yes"]) == 3  # database name refused
    get_settings.cache_clear()


def test_init_is_idempotent_seed_is_repeatable_reset_only_touches_own_tables(pg_cluster):
    name = "schemasentinel_tools_test"
    with pg_cluster.connect("postgres", autocommit=True) as a:
        a.execute(f"DROP DATABASE IF EXISTS {name}")
        a.execute(f"CREATE DATABASE {name}")
    url = pg_cluster.sqlalchemy_url(name)
    init_db(url)
    init_db(url)  # second run is a no-op
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text("create table unrelated_user_table (id int)"))
        c.execute(text("insert into unrelated_user_table values (1)"))
    r1 = seed(url)
    r2 = seed(url)
    # the demo repository only exists once it is created (phase 10); either way seeding must be repeatable and never duplicate
    assert r1["seeded"] == r2["seeded"]
    if r1["seeded"]:
        assert r1["created"] is True and r2["created"] is False
        with eng.connect() as c:
            assert c.execute(text("select count(*) from repositories")).scalar() == 1
    reset_mod.reset(url)
    insp = inspect(eng)
    assert "analyses" in insp.get_table_names()
    with eng.connect() as c:
        assert c.execute(text("select count(*) from repositories")).scalar() == 0
        assert c.execute(text("select count(*) from unrelated_user_table")).scalar() == 1  # foreign tables survive a reset


def test_init_refuses_a_non_utf8_database_with_a_clear_message(pg_cluster):
    """Regression for D15: a SQL_ASCII database used to fail with an opaque TypeError."""
    import pytest

    from app.database.init import DatabaseEncodingError

    name = "schemasentinel_ascii_test"
    with pg_cluster.connect("postgres", autocommit=True) as a:
        a.execute(f"DROP DATABASE IF EXISTS {name}")
        a.execute(f"CREATE DATABASE {name} ENCODING 'SQL_ASCII' TEMPLATE template0")
    with pytest.raises(DatabaseEncodingError, match="createdb -E UTF8"):
        init_db(pg_cluster.sqlalchemy_url(name))
