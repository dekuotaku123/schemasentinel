"""Bounded, read-only repository scanning.

* never follows symbolic links,
* never reads ``.git`` internals, virtual environments, ``node_modules``, build output,
* respects the repository's ``.gitignore`` plus user supplied exclusion patterns,
* skips binary and oversized files,
* hard limits on file count and total bytes.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

import pathspec

from app.analysis.dependencies.models import ScanSummary

DEFAULT_EXCLUDE_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "env", ".env", "node_modules", "__pycache__", "build", "dist", ".tox",
    "site-packages", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".idea", ".vscode", ".eggs", "target", ".next", "coverage",
}
CONFIG_NAMES = (".schemasentinel.json",)


@dataclass
class ScanLimits:
    max_file_bytes: int = 1_000_000
    max_files: int = 5_000
    max_total_bytes: int = 100_000_000


@dataclass
class ScanResult:
    root: Path
    files: list[Path] = field(default_factory=list)  # relative, python only
    summary: ScanSummary | None = None


def _skip(summary: ScanSummary, reason: str, rel: str) -> None:
    summary.files_skipped[reason] = summary.files_skipped.get(reason, 0) + 1
    if len(summary.skipped_examples) < 20:
        summary.skipped_examples.append(f"{rel} ({reason})")


def load_user_config(root: Path) -> dict:
    for name in CONFIG_NAMES:
        p = root / name
        if p.is_file() and not p.is_symlink():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}
    return {}


def scan_repository(root: str | Path, *, exclude_patterns: list[str] | None = None, limits: ScanLimits | None = None,
                    extensions: tuple[str, ...] = (".py",)) -> ScanResult:
    root = Path(root).resolve()
    limits = limits or ScanLimits()
    summary = ScanSummary(root=str(root))
    if not root.is_dir():
        raise NotADirectoryError(f"{root} is not a directory")
    patterns: list[str] = list(exclude_patterns or [])
    cfg = load_user_config(root)
    patterns.extend(cfg.get("exclude", []) if isinstance(cfg.get("exclude", []), list) else [])
    gi = root / ".gitignore"
    if gi.is_file() and not gi.is_symlink():
        try:
            patterns.extend(gi.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            pass
    spec = pathspec.PathSpec.from_lines("gitwildmatch", patterns)
    result = ScanResult(root=root, summary=summary)
    total = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dir = Path(dirpath).relative_to(root)
        keep = []
        for d in sorted(dirnames):
            rel = (rel_dir / d).as_posix()
            if d in DEFAULT_EXCLUDE_DIRS:
                _skip(summary, "default-excluded directory", rel)
            elif (Path(dirpath) / d).is_symlink():
                _skip(summary, "symlink", rel)
            elif spec.match_file(rel + "/"):
                _skip(summary, "excluded by .gitignore/user pattern", rel)
            else:
                keep.append(d)
        dirnames[:] = keep
        for f in sorted(filenames):
            rel = (rel_dir / f).as_posix()
            full = Path(dirpath) / f
            if not f.endswith(extensions):
                continue
            if full.is_symlink():
                _skip(summary, "symlink", rel)
                continue
            if spec.match_file(rel):
                _skip(summary, "excluded by .gitignore/user pattern", rel)
                continue
            try:
                size = full.stat().st_size
            except OSError:
                _skip(summary, "unreadable", rel)
                continue
            if size > limits.max_file_bytes:
                _skip(summary, "file too large", rel)
                continue
            if len(result.files) >= limits.max_files or total + size > limits.max_total_bytes:
                summary.truncated = True
                _skip(summary, "scan limit reached", rel)
                continue
            total += size
            result.files.append(Path(rel))
    summary.files_scanned = len(result.files)
    summary.bytes_read = total
    return result


def read_source(root: Path, rel: Path) -> tuple[str | None, str | None, str | None]:
    """Return (text, sha256, skip_reason); rejects binary content."""
    p = root / rel
    try:
        raw = p.read_bytes()
    except OSError as ex:
        return None, None, f"unreadable: {ex.strerror}"
    if b"\x00" in raw[:8192]:
        return None, None, "binary file"
    return raw.decode("utf-8", errors="replace"), hashlib.sha256(raw).hexdigest(), None
