"""Administrator API (/api/v1/admin): currently the LLM switch.

Access needs `Authorization: Bearer <SS_ADMIN_TOKEN>`.  Without a configured token (>= 12 characters) every admin endpoint answers
403 `admin_disabled`, so a default install exposes nothing.  Repeated wrong tokens from one client are throttled (429).
"""

from __future__ import annotations

import hmac
import logging
import threading
import time
from collections import defaultdict, deque

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.agents.llm import llm_status
from app.api.deps import get_ctx, get_db
from app.core.errors import ApiError
from app.core.llm_switch import SETTING_KEY, switch
from app.core.settings import ADMIN_TOKEN_MIN_LENGTH
from app.models import AppSetting
from app.models.base import utcnow
from app.services.analysis import Ctx

log = logging.getLogger("schemasentinel.admin")

MAX_FAILURES = 10
FAILURE_WINDOW_S = 600.0


class _Throttle:
    """Counts failed admin logins per client address in a sliding window."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._fails: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, q: deque[float], now: float) -> None:
        while q and now - q[0] > FAILURE_WINDOW_S:
            q.popleft()

    def blocked(self, client: str) -> bool:
        with self._lock:
            q = self._fails[client]
            self._prune(q, time.monotonic())
            return len(q) >= MAX_FAILURES

    def fail(self, client: str) -> None:
        with self._lock:
            q = self._fails[client]
            now = time.monotonic()
            self._prune(q, now)
            q.append(now)

    def reset(self, client: str) -> None:
        with self._lock:
            self._fails.pop(client, None)


throttle = _Throttle()


def require_admin(request: Request) -> None:
    settings = request.app.state.settings
    if not settings.admin_enabled:
        raise ApiError(403, "admin_disabled", f"The admin panel is disabled. Set SS_ADMIN_TOKEN (at least {ADMIN_TOKEN_MIN_LENGTH} characters) and restart.")
    client = request.client.host if request.client else "unknown"
    if throttle.blocked(client):
        raise ApiError(429, "too_many_attempts", "Too many failed sign-in attempts. Try again in a few minutes.")
    auth = request.headers.get("authorization", "")
    scheme, _, given = auth.partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(given.strip().encode(), settings.admin_token.strip().encode()):
        throttle.fail(client)
        log.warning("rejected admin request from %s", client)
        raise ApiError(401, "unauthorized", "Wrong or missing admin password.")
    throttle.reset(client)


router = APIRouter(prefix="/api/v1/admin", tags=["admin"], dependencies=[Depends(require_admin)])


class LlmSwitchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


def _llm_view(ctx: Ctx) -> dict:
    # llm_status() sends no request at all while the switch is off
    st = llm_status(ctx.agent_config)
    return {**switch.state(), "model": st["model"], "status": st["status"], "detail": st["detail"]}


@router.get("/session")
def admin_session() -> dict:
    """Validates the admin password (used by the sign-in form)."""
    return {"ok": True}


@router.get("/llm")
def get_llm_switch(ctx: Ctx = Depends(get_ctx)) -> dict:
    return _llm_view(ctx)


@router.put("/llm")
def set_llm_switch(body: LlmSwitchBody, request: Request, db: Session = Depends(get_db), ctx: Ctx = Depends(get_ctx)) -> dict:
    row = db.get(AppSetting, SETTING_KEY)
    value = {"enabled": body.enabled}
    if row is None:
        db.add(AppSetting(key=SETTING_KEY, value=value, updated_at=utcnow()))
    else:
        row.value, row.updated_at = value, utcnow()
    db.commit()  # persist first: the in-process switch only changes once the choice is stored
    switch.set(body.enabled)
    client = request.client.host if request.client else "unknown"
    log.info("LLM switch set to %s by admin (%s)", "ON" if body.enabled else "OFF", client)
    return _llm_view(ctx)


def load_stored_switch(session_factory) -> None:
    """Apply the administrator's stored choice at startup (keeps the configured default if none is stored or the DB is not ready)."""
    try:
        with session_factory() as db:
            row = db.get(AppSetting, SETTING_KEY)
            if row is not None and isinstance(row.value, dict) and isinstance(row.value.get("enabled"), bool):
                switch.apply_stored(row.value["enabled"], row.updated_at)
    except Exception as ex:  # noqa: BLE001 - e.g. database not migrated yet; the default stays in force and is reported
        log.warning("could not read the stored LLM switch (%s); using SS_LLM_ENABLED", type(ex).__name__)
