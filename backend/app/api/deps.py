from __future__ import annotations

import uuid
from collections.abc import Iterator

from fastapi import Depends, Query, Request
from sqlalchemy.orm import Session

from app.services.analysis import Ctx, get_analysis


def get_db(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as db:
        yield db


def get_ctx(request: Request) -> Ctx:
    return request.app.state.ctx


def analysis_dep(analysis_id: uuid.UUID, db: Session = Depends(get_db)):
    return get_analysis(db, analysis_id)


class Paging:
    def __init__(self, request: Request, limit: int | None = Query(None, ge=1), offset: int = Query(0, ge=0)):
        s = request.app.state.settings
        self.limit = min(limit or s.default_page_size, s.max_page_size)
        self.offset = offset
