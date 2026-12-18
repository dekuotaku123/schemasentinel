"""Sandbox runner: execute a migration sequence in a disposable PostgreSQL database and record what actually happened.

Safety properties (see docs/SANDBOX_SECURITY.md):
* the database/cluster is created for this run and destroyed afterwards; cleanup is verified and reported;
* statements run as a non-superuser role with statement/lock/idle timeouts, a connection limit, and a wall-clock watchdog;
* every statement passes the independent execution policy (``policy.py``) first - blocked / unrecognised statements are NOT executed;
* statements are sent with ``prepare=True`` (extended protocol), which PostgreSQL rejects if the text holds more than one command;
* application SQL is only ever PREPAREd (parsed/analysed), never executed;
* no production DSN is accepted anywhere in this module: the baseline is SQL text, never a live connection.

Execution success is NOT application compatibility; both are reported separately.
"""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import psycopg
from psycopg import sql as pgsql

from app.analysis.dependencies.models import RepoAnalysis
from app.analysis.parser.operations import ParsedMigration, ParsedStatement
from app.analysis.schema.changes import SchemaChange
from app.analysis.schema.diff import diff_schemas
from app.analysis.schema.inspector import inspect_connection
from app.analysis.schema.model import SchemaModel
from app.sandbox import checks
from app.sandbox.cluster import CleanupReport, ClusterError, LocalCluster, local_cluster_available
from app.sandbox.policy import PolicyDecision, Verdict, evaluate_statement, split_statements


@dataclass
class SandboxOptions:
    statement_timeout_ms: int = 15_000
    lock_timeout_ms: int = 3_000
    idle_in_tx_timeout_ms: int = 30_000
    hard_timeout_s: float = 60.0  # wall-clock watchdog per statement (cancels even if statement_timeout was overridden by a SET)
    connection_limit: int = 5
    stop_on_failure: bool = True
    stop_on_unexecuted: bool = True  # stop at the first blocked/manual-review/unresolved statement (later results would be unreliable)
    transactional_alembic: bool = True  # Alembic runs each migration in one transaction by default
    allowed_extensions: frozenset[str] = frozenset()
    collect_data_facts: bool = True
    check_application: bool = True
    backend: str = "local"  # local | docker
    max_dep_checks: int = 2_000


@dataclass
class StatementResult:
    index: int
    migration_file: str
    migration_id: str | None
    line_start: int
    sql: str
    policy: dict
    status: str  # EXECUTED | FAILED | BLOCKED | MANUAL_REVIEW | SKIPPED_UNRESOLVED | SKIPPED_PRIOR_FAILURE | SKIPPED_PRIOR_UNEXECUTED | ROLLED_BACK
    duration_ms: float = 0.0
    error: dict | None = None
    note: str | None = None

    def as_dict(self) -> dict:
        d = self.__dict__.copy()
        return d


@dataclass
class SandboxResult:
    status: str  # COMPLETED | FAILED | INCOMPLETE | BASELINE_FAILED | UNAVAILABLE | ERROR
    backend: str
    started_at: str
    finished_at: str
    duration_ms: float
    server_version: str | None = None
    server_major: int | None = None
    role: str = "ss_runner (NOSUPERUSER, NOCREATEDB, NOCREATEROLE, NOREPLICATION)"
    statements: list[StatementResult] = field(default_factory=list)
    baseline: dict = field(default_factory=dict)
    synthetic: dict = field(default_factory=dict)
    data_provenance: str = "NONE"  # NONE | SYNTHETIC
    data_facts: dict[str, int] = field(default_factory=dict)
    schema_before: SchemaModel | None = None
    schema_after: SchemaModel | None = None
    actual_changes: list[SchemaChange] = field(default_factory=list)
    static_crosscheck: list[dict] = field(default_factory=list)  # differences between static simulation and the real catalog
    crosscheck_status: str = "NOT_RUN"
    queries_before: list[checks.QueryCheck] = field(default_factory=list)
    queries_after: list[checks.QueryCheck] = field(default_factory=list)
    queries_introduced: list[checks.QueryCheck] = field(default_factory=list)
    structural_introduced: list[dict] = field(default_factory=list)
    orm_before: list[checks.OrmIssue] = field(default_factory=list)
    orm_after: list[checks.OrmIssue] = field(default_factory=list)
    orm_introduced: list[checks.OrmIssue] = field(default_factory=list)
    cleanup: CleanupReport | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def executed(self) -> list[StatementResult]:
        return [s for s in self.statements if s.status == "EXECUTED"]

    @property
    def failed(self) -> list[StatementResult]:
        return [s for s in self.statements if s.status == "FAILED"]

    @property
    def not_executed(self) -> list[StatementResult]:
        return [s for s in self.statements if s.status not in ("EXECUTED", "FAILED", "ROLLED_BACK")]

    def summary(self) -> dict:
        return {"status": self.status, "backend": self.backend, "server_version": self.server_version, "started_at": self.started_at,
                "finished_at": self.finished_at, "duration_ms": round(self.duration_ms, 1), "statement_count": len(self.statements),
                "executed": len(self.executed), "failed": len(self.failed), "not_executed": len(self.not_executed),
                "data_provenance": self.data_provenance, "cleanup": self.cleanup.as_dict() if self.cleanup else None,
                "queries_introduced": len(self.queries_introduced), "orm_introduced": len(self.orm_introduced),
                "structural_introduced": len(self.structural_introduced), "crosscheck": self.crosscheck_status, "notes": self.notes}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _err(ex: psycopg.Error) -> dict:
    d = getattr(ex, "diag", None)
    return {"sqlstate": getattr(ex, "sqlstate", None), "type": type(ex).__name__,
            "message": (getattr(d, "message_primary", None) or str(ex)).strip()[:500],
            "detail": (getattr(d, "message_detail", None) or "")[:300] or None, "hint": (getattr(d, "message_hint", None) or "")[:300] or None,
            "table": getattr(d, "table_name", None), "column": getattr(d, "column_name", None), "constraint": getattr(d, "constraint_name", None)}


class SandboxRunner:
    def __init__(self, options: SandboxOptions | None = None, cluster: LocalCluster | None = None):
        self.o = options or SandboxOptions()
        self._external_cluster = cluster

    # ------------------------------------------------------------------------------------------------ public
    def run(self, *, baseline_sql: str, migrations: list[ParsedMigration], static_changes: list[SchemaChange] | None = None,
            static_proposed: SchemaModel | None = None, repo: RepoAnalysis | None = None, synthetic_sql: str | None = None) -> SandboxResult:
        t0 = time.monotonic()
        started = _now()
        res = SandboxResult(status="ERROR", backend=self.o.backend, started_at=started, finished_at=started, duration_ms=0.0)
        if self.o.backend != "local":
            res.status, res.notes = "UNAVAILABLE", [f"backend {self.o.backend!r} is not available in this environment"]
            return self._finish(res, t0)
        ok, why = local_cluster_available()
        if not ok and self._external_cluster is None:
            res.status, res.notes = "UNAVAILABLE", [why]
            return self._finish(res, t0)
        cluster = self._external_cluster or LocalCluster(max_connections=max(20, self.o.connection_limit * 4))
        own = self._external_cluster is None
        db = "ss_" + secrets.token_hex(6)
        role = "ss_runner_" + secrets.token_hex(4)
        role_pw = secrets.token_urlsafe(24)
        admin = None
        cleanup: CleanupReport | None = None
        try:
            if own:
                cluster.start()
            res.server_version = cluster.version
            res.server_major = int((cluster.version or "0").split(".")[0].split()[0]) if cluster.version else None
            admin = cluster.connect("postgres", autocommit=True)
            self._provision(admin, db, role, role_pw)
            self._reconnect = lambda: cluster.connect(db, user=role, password=role_pw, autocommit=True, options=self._conn_options())
            conn = self._reconnect()
            try:
                res.role = f"{role} (NOSUPERUSER, NOCREATEDB, NOCREATEROLE, NOREPLICATION, CONNECTION LIMIT {self.o.connection_limit})"
                self._execute_all(conn, admin, res, baseline_sql, migrations, static_changes or [], static_proposed, repo, synthetic_sql)
            finally:
                for c in {id(x): x for x in (conn, getattr(self, "_live_conn", None)) if x is not None}.values():
                    try:
                        c.close()
                    except psycopg.Error:
                        pass
        except ClusterError as ex:
            res.status, res.notes = "UNAVAILABLE", [f"sandbox cluster could not start: {str(ex)[:300]}"]
        except Exception as ex:  # noqa: BLE001 - report, never crash the caller; cleanup still runs below
            res.status = "ERROR"
            res.notes.append(f"internal sandbox error: {type(ex).__name__}: {str(ex)[:300]}")
        finally:
            if admin is not None:
                try:
                    admin.close()
                except psycopg.Error:
                    pass
            cleanup = self._cleanup(cluster, own, db, role)
            res.cleanup = cleanup
        return self._finish(res, t0)

    # ------------------------------------------------------------------------------------------------ internals
    def _finish(self, res: SandboxResult, t0: float) -> SandboxResult:
        res.finished_at = _now()
        res.duration_ms = (time.monotonic() - t0) * 1000
        return res

    def _conn_options(self) -> str:
        return (f"-c statement_timeout={self.o.statement_timeout_ms} -c lock_timeout={self.o.lock_timeout_ms} "
                f"-c idle_in_transaction_session_timeout={self.o.idle_in_tx_timeout_ms} -c search_path=public "
                f"-c standard_conforming_strings=on -c client_min_messages=warning")

    def _provision(self, admin: psycopg.Connection, db: str, role: str, pw: str) -> None:
        admin.execute(pgsql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT {}").format(
            pgsql.Identifier(role), pgsql.Literal(pw), pgsql.Literal(self.o.connection_limit)))
        admin.execute(pgsql.SQL("CREATE DATABASE {} OWNER {}").format(pgsql.Identifier(db), pgsql.Identifier(role)))
        admin.execute(pgsql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(pgsql.Identifier(db)))
        admin.execute(pgsql.SQL("ALTER ROLE {} SET statement_timeout = {}").format(pgsql.Identifier(role), pgsql.Literal(f"{self.o.statement_timeout_ms}ms")))
        admin.execute(pgsql.SQL("ALTER ROLE {} SET lock_timeout = {}").format(pgsql.Identifier(role), pgsql.Literal(f"{self.o.lock_timeout_ms}ms")))
        admin.execute(pgsql.SQL("ALTER ROLE {} SET idle_in_transaction_session_timeout = {}").format(
            pgsql.Identifier(role), pgsql.Literal(f"{self.o.idle_in_tx_timeout_ms}ms")))

    def _cleanup(self, cluster: LocalCluster, own: bool, db: str, role: str) -> CleanupReport:
        if own:
            return cluster.stop()
        # shared cluster (tests): drop what we created and verify
        details: list[str] = []
        try:
            with cluster.connect("postgres", autocommit=True) as a:
                a.execute(pgsql.SQL("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = {}").format(pgsql.Literal(db)))
                a.execute(pgsql.SQL("DROP DATABASE IF EXISTS {}").format(pgsql.Identifier(db)))
                a.execute(pgsql.SQL("DROP ROLE IF EXISTS {}").format(pgsql.Identifier(role)))
                left = a.execute("SELECT (SELECT count(*) FROM pg_database WHERE datname = %s), (SELECT count(*) FROM pg_roles WHERE rolname = %s)",
                                 (db, role)).fetchone()
            ok = left == (0, 0)
            if not ok:
                details.append(f"leftover objects: {left}")
            return CleanupReport("CLEAN" if ok else "PARTIAL", True, ok, True, details or ["dropped database and role on shared cluster"])
        except psycopg.Error as ex:
            return CleanupReport("FAILED", True, False, True, [f"cleanup failed: {str(ex)[:200]}"])

    # -- statement execution ------------------------------------------------------------------------
    def _run_one(self, conn: psycopg.Connection, admin: psycopg.Connection, sql: str) -> tuple[dict | None, float]:
        """Execute exactly one statement under the watchdog.  Returns (error dict | None, duration_ms)."""
        pid = conn.info.backend_pid
        fired = threading.Event()

        def _kill() -> None:
            fired.set()
            try:
                admin.execute("SELECT pg_terminate_backend(%s)", (pid,))
            except psycopg.Error:
                pass

        timer = threading.Timer(self.o.hard_timeout_s, _kill)
        timer.daemon = True
        timer.start()
        t = time.monotonic()
        try:
            conn.execute(sql, prepare=True)  # type: ignore[call-overload]
            return None, (time.monotonic() - t) * 1000
        except psycopg.Error as ex:
            e = _err(ex)
            if fired.is_set():
                e["message"] = f"wall-clock watchdog terminated the statement after {self.o.hard_timeout_s}s"
                e["sqlstate"] = e.get("sqlstate") or "57014"
            return e, (time.monotonic() - t) * 1000
        finally:
            timer.cancel()

    def _load_script(self, conn, admin, sql: str, label: str) -> dict:
        """Load baseline / synthetic SQL.  Statements the policy does not allow are skipped (and reported), never executed."""
        out: dict[str, Any] = {"label": label, "executed": 0, "skipped": [], "errors": [], "status": "OK"}
        try:
            parts = split_statements(sql)
        except Exception as ex:  # noqa: BLE001
            out["status"] = "FAILED"
            out["errors"].append({"message": f"cannot split script: {ex}"})
            return out
        for p in parts:
            dec = evaluate_statement(p.text, allowed_extensions=self.o.allowed_extensions)
            if dec.verdict != Verdict.ALLOW:
                out["skipped"].append({"line": p.line_start, "sql": p.text[:200], "verdict": dec.verdict.value, "category": dec.category, "reason": dec.reason})
                continue
            err, _ = self._run_one(conn, admin, p.text)
            if err is None:
                out["executed"] += 1
            elif err.get("sqlstate") == "42P06":  # schema already exists (pg_dump preamble)
                out["skipped"].append({"line": p.line_start, "sql": p.text[:200], "verdict": "SKIPPED", "category": "BENIGN", "reason": err["message"]})
            else:
                out["errors"].append({"line": p.line_start, "sql": p.text[:200], **err})
                out["status"] = "FAILED"
                break
        if out["status"] == "OK" and out["skipped"]:
            out["status"] = "PARTIAL"
        return out

    def _execute_all(self, conn, admin, res: SandboxResult, baseline_sql: str, migrations: list[ParsedMigration], changes: list[SchemaChange],
                     static_proposed: SchemaModel | None, repo: RepoAnalysis | None, synthetic_sql: str | None) -> None:
        # 1. baseline (+ optional synthetic data)
        res.baseline = self._load_script(conn, admin, baseline_sql, "baseline schema")
        if res.baseline["status"] == "FAILED":
            res.status = "BASELINE_FAILED"
            res.notes.append("The baseline schema could not be loaded; no migration was executed.")
            return
        if synthetic_sql:
            res.synthetic = self._load_script(conn, admin, synthetic_sql, "synthetic fixture data")
            res.data_provenance = "SYNTHETIC"
            if res.synthetic["status"] == "FAILED":
                res.notes.append("Synthetic fixture data failed to load; data-dependent checks are limited.")
        res.schema_before = inspect_connection(conn)
        if self.o.check_application and repo is not None:
            deps = repo.dependencies[: self.o.max_dep_checks]
            res.queries_before = checks.validate_application_sql(conn, deps)
            res.orm_before = checks.orm_issues(repo.models, res.schema_before)
            struct_before = checks.structural_dependency_issues(deps, res.schema_before)
        else:
            struct_before = []

        # 2. policy over every statement, then execute in the given order
        by_stmt: dict[tuple[str, int], list[SchemaChange]] = {}
        for c in changes:
            if c.migration_file is not None and c.statement_index is not None:
                by_stmt.setdefault((c.migration_file, c.statement_index), []).append(c)
        halted: str | None = None  # None | "failure" | "unexecuted"
        for m in migrations:
            transactional = self.o.transactional_alembic and m.kind == "alembic"
            in_tx = False
            executed_in_tx: list[StatementResult] = []
            for st in m.statements:
                sr = StatementResult(st.index, st.migration_file, st.migration_id, st.line_start, st.sql[:2000], {}, "SKIPPED_PRIOR_FAILURE")
                res.statements.append(sr)
                if halted:
                    sr.status = "SKIPPED_PRIOR_FAILURE" if halted == "failure" else "SKIPPED_PRIOR_UNEXECUTED"
                    sr.note = "an earlier statement failed" if halted == "failure" else "an earlier statement was not executed, so later state would be unreliable"
                    continue
                dec = self._decide(st)
                sr.policy = dec.as_dict()
                if st.unresolved or not st.sql.strip():
                    sr.status, sr.note = "SKIPPED_UNRESOLVED", st.unsupported_reason or "dynamic / unresolved operation: no concrete SQL to execute"
                    halted = "unexecuted" if self.o.stop_on_unexecuted else None
                    continue
                if dec.verdict != Verdict.ALLOW:
                    sr.status = "BLOCKED" if dec.verdict == Verdict.BLOCK else "MANUAL_REVIEW"
                    sr.note = f"not executed: {dec.reason}"
                    halted = "unexecuted" if self.o.stop_on_unexecuted else None
                    continue
                conn = self._alive(conn, res)
                if transactional and not in_tx:
                    conn.execute("BEGIN")
                    in_tx = True
                if self.o.collect_data_facts and (st.index, ) and by_stmt.get((st.migration_file, st.index)):
                    res.data_facts.update(checks.collect_facts(conn, by_stmt[(st.migration_file, st.index)], res.server_major or 16))
                err, ms = self._run_one(conn, admin, st.sql)
                sr.duration_ms = round(ms, 2)
                if err is None:
                    sr.status = "EXECUTED"
                    executed_in_tx.append(sr)
                    continue
                sr.status, sr.error = "FAILED", err
                if not (conn.closed or conn.broken) and conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
                    try:
                        conn.execute("ROLLBACK")
                        sr.note = "open transaction rolled back"
                        for e in executed_in_tx:
                            e.status, e.note = "ROLLED_BACK", "rolled back because a later statement in the same transaction failed"
                    except psycopg.Error:
                        pass
                in_tx = False
                if self.o.stop_on_failure:
                    halted = "failure"
            if in_tx and not (conn.closed or conn.broken):
                try:
                    conn.execute("COMMIT")
                except psycopg.Error as ex:
                    res.notes.append(f"COMMIT of migration {m.identifier} failed: {str(ex)[:200]}")
        conn = self._alive(conn, res)
        if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
            try:  # migration left a transaction open (e.g. BEGIN without COMMIT): roll it back like a tool would on disconnect
                conn.execute("ROLLBACK")
                res.notes.append("A migration left a transaction open; it was rolled back at the end of the run.")
            except psycopg.Error:
                pass

        # 3. outcome
        if any(s.status == "FAILED" for s in res.statements):
            res.status = "FAILED"
        elif halted == "unexecuted" or any(s.status in ("BLOCKED", "MANUAL_REVIEW", "SKIPPED_UNRESOLVED") for s in res.statements):
            res.status = "INCOMPLETE"
        else:
            res.status = "COMPLETED"

        # 4. resulting schema, comparisons, application checks
        res.schema_after = inspect_connection(conn)
        res.actual_changes = diff_schemas(res.schema_before, res.schema_after)
        if res.status == "COMPLETED" and static_proposed is not None:
            diffs = diff_schemas(static_proposed, res.schema_after)
            res.static_crosscheck = [{"change_type": d.change_type.value, "object": d.object_id, "detail": d.detail} for d in diffs
                                     if d.change_type.value != "POSSIBLE_RENAME_COLUMN"]
            res.crosscheck_status = "MATCH" if not res.static_crosscheck else "MISMATCH"
        elif static_proposed is not None:
            res.crosscheck_status = "SKIPPED_INCOMPLETE_RUN"
        if self.o.check_application and repo is not None and res.status in ("COMPLETED", "FAILED", "INCOMPLETE"):
            deps = repo.dependencies[: self.o.max_dep_checks]
            res.queries_after = checks.validate_application_sql(conn, deps)
            res.queries_introduced = checks.introduced(res.queries_before, res.queries_after)
            res.orm_after = checks.orm_issues(repo.models, res.schema_after)
            res.orm_introduced = checks.new_orm_issues(res.orm_before, res.orm_after)
            res.structural_introduced = checks.new_structural_issues(struct_before, checks.structural_dependency_issues(deps, res.schema_after))
            if res.status != "COMPLETED":
                res.notes.append("The migration did not run to completion; application checks describe the partially migrated schema.")

    def _alive(self, conn: psycopg.Connection, res: SandboxResult) -> psycopg.Connection:
        """Return a usable connection: reconnect if the previous backend was terminated (e.g. by the watchdog)."""
        if conn.closed or conn.broken:
            res.notes.append("The sandbox session was terminated (watchdog / server); a fresh session was opened to inspect the resulting state.")
            conn = self._reconnect()
            self._live_conn = conn
        return conn

    def _decide(self, st: ParsedStatement) -> PolicyDecision:
        if not st.sql.strip():
            return PolicyDecision(Verdict.MANUAL_REVIEW, "EMPTY", "no SQL text")
        return evaluate_statement(st.sql, allowed_extensions=self.o.allowed_extensions)


def sandbox_available() -> tuple[bool, str]:
    return local_cluster_available()
