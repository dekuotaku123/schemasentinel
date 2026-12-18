"""Docker backend for the sandbox (disposable PostgreSQL container).

STATUS: IMPLEMENTED but NOT VERIFIED in the development environment (no Docker daemon was available).  The command
construction is unit-tested; starting a real container was never exercised.  Use the local backend where Docker is absent.

Hardening applied to the container (see docs/SANDBOX_SECURITY.md):
no host mounts, no Docker socket, all capabilities dropped except those initdb needs, no-new-privileges, read-only root
filesystem with tmpfs data dir, memory / CPU / PID limits, port published on 127.0.0.1 only, random admin password,
container removed (and its absence verified) on stop.
"""

from __future__ import annotations

import secrets
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass

import psycopg

from app.sandbox.cluster import CleanupReport, ClusterError

DEFAULT_IMAGE = "postgres:16-alpine"


def docker_available() -> tuple[bool, str]:
    exe = shutil.which("docker")
    if not exe:
        return False, "docker CLI not found"
    try:
        r = subprocess.run([exe, "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired) as ex:
        return False, f"docker not usable: {ex}"
    return (True, r.stdout.strip()) if r.returncode == 0 else (False, "docker daemon is not reachable")


@dataclass
class DockerLimits:
    memory: str = "512m"
    cpus: str = "1.0"
    pids: int = 256
    tmpfs_size: str = "512m"


def build_run_command(name: str, port: int, password: str, *, image: str = DEFAULT_IMAGE, limits: DockerLimits | None = None,
                      admin_user: str = "ss_admin") -> list[str]:
    lim = limits or DockerLimits()
    return [
        "docker", "run", "-d", "--rm", "--name", name,
        "--cap-drop", "ALL", *sum((["--cap-add", c] for c in ("CHOWN", "SETUID", "SETGID", "FOWNER", "DAC_OVERRIDE")), []),
        "--security-opt", "no-new-privileges",
        "--read-only", "--tmpfs", "/tmp", "--tmpfs", "/var/run/postgresql",
        "--tmpfs", f"/var/lib/postgresql/data:rw,size={lim.tmpfs_size},uid=70,gid=70,mode=700",
        "--memory", lim.memory, "--memory-swap", lim.memory, "--cpus", lim.cpus, "--pids-limit", str(lim.pids),
        "-p", f"127.0.0.1:{port}:5432",
        "-e", f"POSTGRES_USER={admin_user}", "-e", f"POSTGRES_PASSWORD={password}",
        image, "-c", "fsync=off", "-c", "max_connections=30", "-c", "shared_buffers=32MB", "-c", "temp_file_limit=256MB",
        "-c", "password_encryption=scram-sha-256", "-c", "log_statement=none",
    ]


class DockerCluster:
    ADMIN_USER = "ss_admin"

    def __init__(self, image: str = DEFAULT_IMAGE, limits: DockerLimits | None = None):
        ok, why = docker_available()
        if not ok:
            raise ClusterError(why)
        self.image, self.limits = image, limits or DockerLimits()
        self.name = "ss_pg_" + secrets.token_hex(5)
        self.admin_password = secrets.token_urlsafe(24)
        self.port: int | None = None
        self.version: str | None = None
        self.dir = None

    def start(self) -> DockerCluster:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        r = subprocess.run(build_run_command(self.name, self.port, self.admin_password, image=self.image, limits=self.limits),
                           capture_output=True, text=True, timeout=120, check=False)
        if r.returncode != 0:
            raise ClusterError(f"docker run failed: {r.stderr.strip()[:300]}")
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                with self.connect("postgres", autocommit=True) as c:
                    self.version = c.execute("SHOW server_version").fetchone()[0]
                    c.execute("REVOKE CONNECT ON DATABASE postgres FROM PUBLIC")
                    c.execute("REVOKE CONNECT ON DATABASE template1 FROM PUBLIC")
                return self
            except psycopg.Error:
                time.sleep(0.5)
        self.stop()
        raise ClusterError("container did not become ready in 60s")

    def stop(self) -> CleanupReport:
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, text=True, timeout=60, check=False)
        r = subprocess.run(["docker", "ps", "-a", "--filter", f"name=^{self.name}$", "--format", "{{.ID}}"], capture_output=True, text=True,
                           timeout=30, check=False)
        gone = r.returncode == 0 and not r.stdout.strip()
        return CleanupReport("CLEAN" if gone else "FAILED", gone, gone, True, [] if gone else [f"container {self.name} still present"])

    def dsn(self, dbname: str = "postgres", user: str | None = None, password: str | None = None) -> str:
        return (f"host=127.0.0.1 port={self.port} dbname={dbname} user={user or self.ADMIN_USER} "
                f"password={password or self.admin_password} connect_timeout=10")

    def connect(self, dbname: str = "postgres", *, user: str | None = None, password: str | None = None, autocommit: bool = False, **kw) -> psycopg.Connection:
        return psycopg.connect(self.dsn(dbname, user, password), autocommit=autocommit, **kw)

    def __enter__(self) -> DockerCluster:
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()
