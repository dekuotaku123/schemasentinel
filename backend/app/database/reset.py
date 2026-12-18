"""Safe database reset: removes and recreates *SchemaSentinel's own tables* through Alembic (downgrade base -> upgrade head).
It never drops a database or touches tables it does not own.

Safeguards: requires --yes; refuses non-local hosts unless --allow-remote; refuses a database whose name does not start with
'schemasentinel' unless --allow-any-name.   Usage: python -m app.database.reset --yes
"""

from __future__ import annotations

import argparse
import sys

from sqlalchemy.engine import make_url

from alembic import command
from app.database.init import alembic_config

LOCAL_HOSTS = {None, "", "localhost", "127.0.0.1", "::1"}


def check_target(url: str, *, allow_remote: bool = False, allow_any_name: bool = False) -> str | None:
    """Returns a refusal reason, or None when the target is acceptable."""
    u = make_url(url)
    if u.host not in LOCAL_HOSTS and not allow_remote:
        return f"refusing to reset a non-local database host ({u.host}); pass --allow-remote if this is intended"
    if not (u.database or "").startswith("schemasentinel") and not allow_any_name:
        return f"refusing to reset database {u.database!r}: its name does not start with 'schemasentinel' (pass --allow-any-name to override)"
    return None


def reset(url: str) -> None:
    cfg = alembic_config(url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--yes", action="store_true", help="confirm the reset")
    ap.add_argument("--allow-remote", action="store_true")
    ap.add_argument("--allow-any-name", action="store_true")
    a = ap.parse_args(argv)
    from app.core.settings import get_settings

    url = get_settings().database_url
    if not a.yes:
        print("This deletes all SchemaSentinel analyses, findings and reports. Re-run with --yes to confirm.", file=sys.stderr)
        return 2
    why = check_target(url, allow_remote=a.allow_remote, allow_any_name=a.allow_any_name)
    if why:
        print(why, file=sys.stderr)
        return 3
    reset(url)
    print("SchemaSentinel tables were recreated (empty).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
