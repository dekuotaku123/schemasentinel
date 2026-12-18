"""Database initialisation: apply Alembic migrations (idempotent).   Usage: python -m app.database.init"""

from __future__ import annotations

import sys
from pathlib import Path

import psycopg
from alembic.config import Config
from sqlalchemy.engine import make_url

from alembic import command

BACKEND = Path(__file__).resolve().parents[2]


def alembic_config(url: str) -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return cfg


class DatabaseEncodingError(RuntimeError):
    """The application database is not UTF8; initialising it would fail later with an opaque error (debt D15)."""


def ensure_utf8(url: str) -> None:
    """Raise a clear error if the target database's encoding is not UTF8."""
    # plain psycopg, not SQLAlchemy: the SQLAlchemy dialect itself fails on a SQL_ASCII server while connecting
    u = make_url(url)
    with psycopg.connect(
        host=u.host, port=u.port, user=u.username, password=u.password, dbname=u.database, autocommit=True
    ) as conn:
        row = conn.execute("SHOW server_encoding").fetchone()
    encoding = row[0] if row else None
    if str(encoding).upper() != "UTF8":
        raise DatabaseEncodingError(
            f"the application database uses encoding {encoding!r}, but SchemaSentinel needs UTF8. "
            "Recreate it with: createdb -E UTF8 -T template0 <name>"
        )


def init_db(url: str) -> None:
    ensure_utf8(url)
    command.upgrade(alembic_config(url), "head")


def main() -> int:
    from app.core.settings import get_settings

    try:
        init_db(get_settings().database_url)
    except DatabaseEncodingError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print("database is at the latest migration")
    return 0


if __name__ == "__main__":
    sys.exit(main())
