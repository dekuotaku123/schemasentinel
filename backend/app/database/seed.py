"""Repeatable seed: registers the bundled demo repository (no analyses, findings or other records are fabricated).
Usage: python -m app.database.seed"""

from __future__ import annotations

import sys

from sqlalchemy import select

from app.core.settings import REPO_ROOT, get_settings
from app.database.session import make_engine, make_session_factory
from app.models import Repository


def seed(url: str) -> dict:
    demo = (REPO_ROOT / "demo-repository").resolve()
    engine = make_engine(url)
    try:
        with make_session_factory(engine)() as s:
            if not demo.is_dir():
                return {"seeded": False, "reason": f"{demo} does not exist"}
            row = s.scalar(select(Repository).where(Repository.path == str(demo)))
            created = row is None
            if created:
                s.add(Repository(path=str(demo), name="SchemaSentinel demo repository", exclude_patterns=[]))
                s.commit()
            return {"seeded": True, "created": created, "path": str(demo)}
    finally:
        engine.dispose()


def main() -> int:
    print(seed(get_settings().database_url))
    return 0


if __name__ == "__main__":
    sys.exit(main())
