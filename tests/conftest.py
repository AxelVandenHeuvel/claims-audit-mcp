"""Shared fixtures: every test gets its own freshly seeded database.

The server reads its paths from environment variables on every call, so pointing
those variables at a temporary database isolates each test from `data/claims.db`
and from every other test.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from claims_mcp.config import DB_PATH_ENV, POLICY_DIR_ENV, PROJECT_ROOT
from claims_mcp.seed import seed_database

REAL_POLICY_DIR = PROJECT_ROOT / "data" / "policies"


@pytest.fixture
def policy_dir() -> Path:
    return REAL_POLICY_DIR


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "claims.db"
    seed_database(path)
    monkeypatch.setenv(DB_PATH_ENV, str(path))
    monkeypatch.setenv(POLICY_DIR_ENV, str(REAL_POLICY_DIR))
    return path


@pytest.fixture
def anyio_backend() -> str:
    """Run async tests on asyncio only (trio is not a dependency)."""
    return "asyncio"
