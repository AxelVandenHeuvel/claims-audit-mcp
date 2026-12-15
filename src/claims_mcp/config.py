"""Runtime settings: where the database and policy docs live.

Both paths default to the repository's `data/` folder and can be overridden with
environment variables, which is how tests point the server at a temporary database.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

DB_PATH_ENV = "CLAIMS_DB_PATH"
POLICY_DIR_ENV = "CLAIMS_POLICY_DIR"
LOG_LEVEL_ENV = "CLAIMS_LOG_LEVEL"  # read once, when the server module is imported


@dataclass(frozen=True)
class Settings:
    db_path: Path
    policy_dir: Path


def load_settings() -> Settings:
    """Read settings from the environment on every call (cheap, and test-friendly)."""
    db_path = os.environ.get(DB_PATH_ENV) or PROJECT_ROOT / "data" / "claims.db"
    policy_dir = os.environ.get(POLICY_DIR_ENV) or PROJECT_ROOT / "data" / "policies"
    return Settings(db_path=Path(db_path).resolve(), policy_dir=Path(policy_dir).resolve())
