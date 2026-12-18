"""Throw-away local PostgreSQL clusters.

A cluster is created with ``initdb`` in a private temporary directory, listens on
127.0.0.1 on a random port with SCRAM authentication and a random password, and is
destroyed (process stopped, directory removed) when finished.  It never reads
production credentials.

Isolation is weaker than the Docker backend (it shares the host kernel, filesystem
namespace and loopback interface).  The execution safety policy and the
least-privilege role are therefore *not optional*, see ``docs/SANDBOX_SECURITY.md``.
"""

from __future__ import annotations

import atexit
import glob
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import psycopg


class ClusterError(RuntimeError):
    pass


def find_pg_bin_dir() -> Path | None:
    env = os.environ.get("SS_PG_BIN_DIR")
    if env and (Path(env) / ("initdb.exe" if os.name == "nt" else "initdb")).exists():
        return Path(env)
    pgc = shutil.which("pg_config")
    if pgc:
        try:
            out = subprocess.run([pgc, "--bindir"], capture_output=True, text=True, timeout=10).stdout.strip()
            if out and (Path(out) / ("initdb.exe" if os.name == "nt" else "initdb")).exists():
                return Path(out)
        except Exception:  # noqa: BLE001
            pass
    patterns = ["/usr/lib/postgresql/*/bin", "/usr/pgsql-*/bin", "/opt/homebrew/opt/postgresql@*/bin",
                "C:/Program Files/PostgreSQL/*/bin"]
    cands: list[str] = []
    for p in patterns:
        cands.extend(glob.glob(p))
    if cands:
        def ver(p: str) -> int:
            digits = "".join(ch if ch.isdigit() else " " for ch in p).split()
            return int(digits[-1]) if digits else 0
        return Path(sorted(cands, key=ver)[-1])
    which = shutil.which("initdb")
    return Path(which).parent if which else None


def local_cluster_available() -> tuple[bool, str]:
    b = find_pg_bin_dir()
    if b is None:
        return False, "PostgreSQL server binaries (initdb/pg_ctl) not found; set SS_PG_BIN_DIR"
    if os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() == 0:
        import pwd
        try:
            pwd.getpwnam("postgres")
        except KeyError:
            return False, "running as root and no 'postgres' OS user exists to run the server"
    return True, f"PostgreSQL binaries at {b}"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class CleanupReport:
    status: str  # CLEAN | PARTIAL | FAILED
    process_stopped: bool
    data_dir_removed: bool
    port_released: bool
    details: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"status": self.status, "process_stopped": self.process_stopped,
                "data_dir_removed": self.data_dir_removed, "port_released": self.port_released, "details": self.details}


_LIVE: dict[str, LocalCluster] = {}


def _reap_all() -> None:
    for c in list(_LIVE.values()):
        try:
            c.stop()
        except Exception:  # noqa: BLE001
            pass


atexit.register(_reap_all)


class LocalCluster:
    """A disposable PostgreSQL cluster on 127.0.0.1."""

    ADMIN_USER = "ss_admin"

    def __init__(self, *, max_connections: int = 30, shared_buffers_mb: int = 32, temp_file_limit_mb: int = 256,
                 base_dir: str | None = None):
        ok, why = local_cluster_available()
        if not ok:
            raise ClusterError(why)
        self.bin = find_pg_bin_dir()
        assert self.bin is not None
        self.max_connections = max_connections
        self.shared_buffers_mb = shared_buffers_mb
        self.temp_file_limit_mb = temp_file_limit_mb
        self.base_dir = base_dir or os.environ.get("SS_SANDBOX_TMP") or tempfile.gettempdir()
        self.dir: Path | None = None
        self.port: int | None = None
        self.admin_password = secrets.token_urlsafe(24)
        self.version: str | None = None
        self._started = False
        self._prefix: list[str] = []
        if os.name == "posix" and os.geteuid() == 0:
            self._prefix = ["runuser", "-u", "postgres", "--"] if shutil.which("runuser") else ["su", "postgres", "-s", "/bin/sh", "-c"]

    # -- process helpers ---------------------------------------------------------------
    def _exe(self, name: str) -> str:
        return str(self.bin / (name + (".exe" if os.name == "nt" else "")))  # type: ignore[operator]

    def _run(self, args: list[str], timeout: int = 90) -> subprocess.CompletedProcess:
        if self._prefix and self._prefix[0] == "su":
            import shlex
            cmd = self._prefix[:-1] + [" ".join(shlex.quote(a) for a in args)]
            cmd = ["su", "postgres", "-s", "/bin/sh", "-c", " ".join(shlex.quote(a) for a in args)]
        else:
            cmd = [*self._prefix, *args]
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env={**os.environ, "LC_ALL": "C"})

    # -- lifecycle --------------------------------------------------------------------------
    def start(self) -> LocalCluster:
        self.dir = Path(tempfile.mkdtemp(prefix="ss_pg_", dir=self.base_dir))
        os.chmod(self.dir, 0o700)
        if self._prefix:
            import pwd
            pw = pwd.getpwnam("postgres")
            os.chown(self.dir, pw.pw_uid, pw.pw_gid)
        data = self.dir / "data"
        sock = self.dir / "sock"
        pwfile = self.dir / "pw"
        pwfile.write_text(self.admin_password)
        if self._prefix:
            os.chown(pwfile, pw.pw_uid, pw.pw_gid)
        try:
            if not self._prefix:
                sock.mkdir(exist_ok=True)
            else:
                self._run(["mkdir", "-p", str(sock)])
            r = self._run([self._exe("initdb"), "-D", str(data), "-U", self.ADMIN_USER, "--pwfile", str(pwfile),
                           "--auth-host=scram-sha-256", "--auth-local=scram-sha-256", "-E", "UTF8", "--no-locale"])
            if r.returncode != 0:
                raise ClusterError(f"initdb failed: {r.stderr.strip()[:500]}")
            pwfile.unlink(missing_ok=True)
            last_err = ""
            for _ in range(5):
                self.port = _free_port()
                opts = (f"-p {self.port} -c listen_addresses=127.0.0.1 -c max_connections={self.max_connections} "
                        f"-c shared_buffers={self.shared_buffers_mb}MB -c fsync=off -c synchronous_commit=off -c full_page_writes=off "
                        f"-c max_wal_size=128MB -c temp_file_limit={self.temp_file_limit_mb}MB -c log_min_messages=warning "
                        f"-c log_statement=none -c password_encryption=scram-sha-256")
                if os.name != "nt":
                    opts += f" -c unix_socket_directories={sock}"
                r = self._run([self._exe("pg_ctl"), "-D", str(data), "-l", str(self.dir / "server.log"), "-w", "-t", "60",
                               "-o", opts, "start"], timeout=90)
                if r.returncode == 0:
                    break
                last_err = (r.stderr or r.stdout).strip()[:400]
            else:
                raise ClusterError(f"pg_ctl start failed: {last_err}")
            self._started = True
            _LIVE[str(self.dir)] = self
            with self.connect("postgres", autocommit=True) as c:
                self.version = c.execute("SHOW server_version").fetchone()[0]
                # least privilege for sandbox roles: they get CONNECT on their own database only (PUBLIC normally may connect to these)
                c.execute("REVOKE CONNECT ON DATABASE postgres FROM PUBLIC")
                c.execute("REVOKE CONNECT ON DATABASE template1 FROM PUBLIC")
            return self
        except Exception:
            self.stop()
            raise

    def stop(self) -> CleanupReport:
        details: list[str] = []
        stopped = True
        data_removed = True
        if self.dir is None:
            return CleanupReport("CLEAN", True, True, True, ["nothing to clean"])
        data = self.dir / "data"
        if (data / "postmaster.pid").exists() or self._started:
            r = self._run([self._exe("pg_ctl"), "-D", str(data), "-m", "immediate", "-w", "-t", "30", "stop"], timeout=60)
            if r.returncode != 0 and (data / "postmaster.pid").exists():
                stopped = False
                details.append(f"pg_ctl stop failed: {(r.stderr or r.stdout).strip()[:200]}")
        self._started = False
        for _ in range(5):
            shutil.rmtree(self.dir, ignore_errors=True)
            if not self.dir.exists():
                break
            time.sleep(0.3)
        data_removed = not self.dir.exists()
        if not data_removed:
            details.append(f"directory {self.dir} could not be removed")
        _LIVE.pop(str(self.dir), None)
        port_released = True
        if self.port:
            with socket.socket() as s:
                port_released = s.connect_ex(("127.0.0.1", self.port)) != 0
            if not port_released:
                details.append(f"port {self.port} still accepts connections")
        ok = stopped and data_removed and port_released
        status = "CLEAN" if ok else ("PARTIAL" if (stopped or data_removed) else "FAILED")
        return CleanupReport(status, stopped, data_removed, port_released, details)

    # -- connections ----------------------------------------------------------------------------
    def dsn(self, dbname: str = "postgres", user: str | None = None, password: str | None = None) -> str:
        return (f"host=127.0.0.1 port={self.port} dbname={dbname} user={user or self.ADMIN_USER} "
                f"password={password or self.admin_password} connect_timeout=10")

    def connect(self, dbname: str = "postgres", *, user: str | None = None, password: str | None = None,
                autocommit: bool = False, **kw) -> psycopg.Connection:
        return psycopg.connect(self.dsn(dbname, user, password), autocommit=autocommit, **kw)

    def sqlalchemy_url(self, dbname: str = "postgres") -> str:
        return f"postgresql+psycopg://{self.ADMIN_USER}:{self.admin_password}@127.0.0.1:{self.port}/{dbname}"

    def __enter__(self) -> LocalCluster:
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()


def cleanup_stale_clusters(max_age_seconds: int = 3600, base_dir: str | None = None) -> list[str]:
    """Remove leftover ``ss_pg_*`` directories whose server process is gone (crash recovery)."""
    removed: list[str] = []
    base = Path(base_dir or os.environ.get("SS_SANDBOX_TMP") or tempfile.gettempdir())
    for d in base.glob("ss_pg_*"):
        try:
            if str(d) in _LIVE or time.time() - d.stat().st_mtime < max_age_seconds:
                continue
            pidfile = d / "data" / "postmaster.pid"
            alive = False
            if pidfile.exists():
                try:
                    pid = int(pidfile.read_text().splitlines()[0])
                    os.kill(pid, 0)
                    alive = True
                except (ValueError, ProcessLookupError, PermissionError, OSError):
                    alive = False
            if not alive:
                shutil.rmtree(d, ignore_errors=True)
                removed.append(str(d))
        except OSError:
            continue
    return removed
