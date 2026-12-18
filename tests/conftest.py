"""Shared fixtures for the repository-level tests (integration and end-to-end)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:  # allow `pytest ../tests` from anywhere
    sys.path.insert(0, str(BACKEND))


@pytest.fixture(scope="session")
def pg_cluster():
    """A throw-away local PostgreSQL cluster (skipped if the server binaries are unavailable)."""
    from app.sandbox.cluster import LocalCluster, local_cluster_available

    ok, why = local_cluster_available()
    if not ok:
        pytest.skip(why)
    c = LocalCluster().start()
    yield c
    report = c.stop()
    assert report.status == "CLEAN", report


def pytest_configure(config):
    for m in ("pg: needs local PostgreSQL binaries", "docker: needs a Docker daemon", "ollama: needs Ollama", "e2e: end-to-end scenario tests"):
        config.addinivalue_line("markers", m)
