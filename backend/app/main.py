"""FastAPI application factory."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from app import __version__
from app.agents.config import AgentConfig
from app.api.admin import load_stored_switch
from app.api.admin import router as admin_router
from app.api.routes import router
from app.core.errors import ApiError
from app.core.llm_switch import switch
from app.core.settings import Settings, get_settings, load_env_file
from app.database.session import make_engine, make_session_factory
from app.services.analysis import Ctx
from app.services.jobs import JobManager

log = logging.getLogger("schemasentinel")
MAX_BODY = 25_000_000


def create_app(settings: Settings | None = None, *, agent_config: AgentConfig | None = None, sandbox_cluster=None) -> FastAPI:
    load_env_file()
    settings = settings or get_settings()
    logging.basicConfig(level=getattr(logging, settings.log_level.upper(), logging.INFO))
    engine = make_engine(settings.database_url, idle_in_transaction_timeout_ms=(settings.job_timeout_seconds + 60) * 1000)
    sf = make_session_factory(engine)
    cfg = agent_config or AgentConfig.from_env()
    jobs = JobManager(settings, sf)
    switch.configure_default(settings.llm_enabled_default)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        load_stored_switch(sf)
        log.info("LLM requests are %s; admin panel %s", "ON" if switch.enabled else "OFF", "enabled" if settings.admin_enabled else "disabled")
        n = jobs.reap_orphans()
        if n:
            log.warning("marked %s interrupted job(s) as FAILED", n)
        yield
        jobs.shutdown()
        engine.dispose()

    app = FastAPI(title="SchemaSentinel API", version=__version__, lifespan=lifespan,
                  description="Agentic database-migration risk analysis and compatibility verification. Deterministic analysis is primary; "
                              "the optional local LLM only plans and explains.")
    app.state.settings, app.state.engine, app.state.session_factory, app.state.jobs = settings, engine, sf, jobs
    app.state.ctx = Ctx(settings=settings, agent_config=cfg, session_factory=sf)
    app.state.sandbox_cluster = sandbox_cluster
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_list, allow_methods=["GET", "POST", "PUT", "DELETE"], allow_headers=["Content-Type", "Authorization"],
                       max_age=600)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        rid = request.headers.get("x-request-id", "")[:64] or uuid.uuid4().hex[:16]
        request.state.request_id = rid
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > MAX_BODY:
            return JSONResponse({"error": {"code": "payload_too_large", "message": f"request body exceeds {MAX_BODY} bytes"}}, 413)
        resp = await call_next(request)
        resp.headers["X-Request-ID"] = rid
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, ex: ApiError):
        return JSONResponse(ex.body(), status_code=ex.status)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, ex: RequestValidationError):
        errs = [{"location": ".".join(str(x) for x in e.get("loc", ())), "message": e.get("msg", "invalid")} for e in ex.errors()[:20]]  # never echo input values
        return JSONResponse({"error": {"code": "validation_error", "message": "the request is not valid", "details": {"errors": errs}}}, status_code=422)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, ex: Exception):
        rid = getattr(request.state, "request_id", "-")
        log.error("unhandled error (request %s): %s", rid, type(ex).__name__, exc_info=ex)  # the traceback stays in the server log
        return JSONResponse({"error": {"code": "internal_error", "message": "an internal error occurred", "request_id": rid}}, status_code=500,
                            headers={"X-Request-ID": rid, "X-Content-Type-Options": "nosniff"})

    app.include_router(router)
    app.include_router(admin_router)
    _mount_frontend(app, settings)
    return app


def _mount_frontend(app: FastAPI, settings: Settings) -> None:
    """Serve the built single-page UI (same origin as the API, so no CORS is needed). Only files inside the dist directory are served."""
    root = settings.frontend_path
    if root is None:
        return
    index = root / "index.html"

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str):
        if path == "api" or path.startswith("api/") or path in ("docs", "redoc", "openapi.json"):
            return JSONResponse({"error": {"code": "not_found", "message": "no such endpoint"}}, status_code=404)
        target = (root / path).resolve() if path else index
        if path and target.is_file() and root in target.parents:
            return FileResponse(target)
        if "." in path.rsplit("/", 1)[-1]:  # a missing asset must not be answered with the HTML shell
            return JSONResponse({"error": {"code": "not_found", "message": "file not found"}}, status_code=404)
        return FileResponse(index)


def app_factory() -> FastAPI:  # uvicorn --factory app.main:app_factory
    return create_app()
