"""Safe path / git-ref handling for repository selection."""

from __future__ import annotations

import re
from pathlib import Path

from app.core.errors import bad_request

_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/~^@{}-]{0,119}$")
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,199}$")


def resolve_repo_path(path: str, roots: list[Path]) -> Path:
    """A repository must be an existing directory under one of the configured roots (SS_REPO_ROOTS)."""
    try:
        p = Path(path).expanduser().resolve()
    except (OSError, RuntimeError):
        raise bad_request("repository path cannot be resolved", "invalid_repository") from None
    if not p.is_dir():
        raise bad_request("repository path is not a directory", "invalid_repository")
    if not any(p == r or p.is_relative_to(r) for r in roots):
        raise bad_request("repository path is outside the configured repository roots (SS_REPO_ROOTS)", "repository_not_allowed")
    return p


def resolve_inside(root: Path, rel: str) -> Path:
    """Resolve `rel` below `root`; reject absolute paths, traversal, symlink escapes, and non-regular files."""
    if not rel or "\x00" in rel or rel.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", rel):
        raise bad_request(f"invalid file path {rel[:80]!r}", "invalid_path")
    p = (root / rel).resolve()
    if not p.is_relative_to(root.resolve()):
        raise bad_request(f"path escapes the repository: {rel[:80]!r}", "invalid_path")
    if not p.is_file():
        raise bad_request(f"not a file: {rel[:80]!r}", "invalid_path")
    return p


def validate_git_ref(ref: str) -> str:
    if not _REF.match(ref or "") or ".." in ref or ref.endswith(("/", ".lock")) or ref.startswith("-"):
        raise bad_request("invalid git ref", "invalid_git_ref")
    return ref
