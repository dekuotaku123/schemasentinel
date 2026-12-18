"""Migration ingestion: validated uploads / inline content, repository files, and local git diffs.

Repository content and `.git/config` are treated as untrusted: git is run without a shell, with hooks, fsmonitor, external diff and
textconv disabled, with global/system configuration ignored, and with a timeout.  Only files below the configured repository roots
are read, and only regular files that resolve inside the selected repository.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from app.core.errors import ApiError, bad_request
from app.core.security import resolve_inside, validate_git_ref

ALLOWED_SUFFIXES = (".sql", ".py")
_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\- ]{0,200}$")
MIGRATION_DIR_HINTS = ("migrations", "migration", "alembic", "versions", "db")


@dataclass
class IncomingFile:
    filename: str
    content: str
    source: str  # upload | inline | repository | git_diff


def check_filename(name: str) -> str:
    base = PurePosixPath(name.replace("\\", "/")).name
    if base != name or not _NAME.match(name) or ".." in name:
        raise bad_request(f"unsafe or invalid migration file name: {name[:80]!r}", "invalid_filename")
    if not name.lower().endswith(ALLOWED_SUFFIXES):
        raise bad_request(f"unsupported migration file type: {name[:80]!r} (expected .sql or Alembic .py)", "unsupported_file_type")
    return name


def decode(data: bytes, name: str, limit: int) -> str:
    if len(data) > limit:
        raise ApiError(413, "file_too_large", f"{name[:80]!r} exceeds the {limit} byte limit")
    if b"\x00" in data[:8192]:
        raise bad_request(f"{name[:80]!r} looks like a binary file", "binary_file")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise bad_request(f"{name[:80]!r} is not valid UTF-8", "invalid_encoding") from None


def repo_files(root: Path, rel_paths: list[str], limit: int) -> list[IncomingFile]:
    out = []
    for rel in rel_paths:
        p = resolve_inside(root, rel)
        check_filename(p.name)
        if p.stat().st_size > limit:
            raise ApiError(413, "file_too_large", f"{rel[:80]!r} exceeds the {limit} byte limit")
        out.append(IncomingFile(p.name, decode(p.read_bytes(), rel, limit), "repository"))
    return out


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "SYSTEMROOT", "TMP", "TEMP", "LANG")}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat",
                "GIT_OPTIONAL_LOCKS": "0"})
    return env


_SAFE_OPTS = ["-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}", "-c", "diff.external=", "-c", "core.pager=cat",
              "-c", "protocol.allow=never", "-c", "core.sshCommand=false", "-c", "core.askPass="]


def _git(root: Path, args: list[str], timeout: int, max_out: int = 4_000_000) -> bytes:
    try:
        r = subprocess.run(["git", *_SAFE_OPTS, "-C", str(root), *args], capture_output=True, timeout=timeout, env=_git_env(), check=False)
    except FileNotFoundError:
        raise ApiError(503, "git_unavailable", "git is not installed on the server") from None
    except subprocess.TimeoutExpired:
        raise ApiError(504, "git_timeout", "git did not finish in time") from None
    if r.returncode != 0:
        msg = r.stderr.decode("utf-8", "replace").strip().splitlines()[:1]
        raise bad_request(f"git failed: {msg[0][:160] if msg else 'unknown error'}", "git_error")
    if len(r.stdout) > max_out:
        raise ApiError(413, "git_output_too_large", "git output is too large")
    return r.stdout


def looks_like_migration(path: str) -> bool:
    p = PurePosixPath(path)
    if p.suffix.lower() == ".sql":
        return True
    return p.suffix.lower() == ".py" and any(part.lower() in MIGRATION_DIR_HINTS for part in p.parts[:-1]) and p.name != "__init__.py" \
        and p.name != "env.py"


def git_diff_files(root: Path, base: str, head: str, timeout: int, limit: int, max_files: int) -> list[IncomingFile]:
    base, head = validate_git_ref(base), validate_git_ref(head)
    _git(root, ["rev-parse", "--is-inside-work-tree"], timeout)
    for ref in (base, head):
        _git(root, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], timeout)
    names = _git(root, ["diff", "--no-ext-diff", "--no-textconv", "--name-only", "--diff-filter=AM", "-z", base, head, "--"], timeout)
    paths = [n for n in names.decode("utf-8", "replace").split("\x00") if n and looks_like_migration(n)]
    if len(paths) > max_files:
        raise bad_request(f"the diff touches {len(paths)} migration files (max {max_files})", "too_many_files")
    out = []
    for n in sorted(paths):
        blob = _git(root, ["cat-file", "blob", f"{head}:{n}"], timeout, max_out=limit + 1)
        out.append(IncomingFile(PurePosixPath(n).name, decode(blob, n, limit), "git_diff"))
    return out
