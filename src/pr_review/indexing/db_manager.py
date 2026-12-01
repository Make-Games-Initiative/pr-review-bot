"""Manage srclight DB files on shared storage."""

from __future__ import annotations

import logging
import time
from pathlib import Path

logger = logging.getLogger(__name__)


class DBManager:
    """Locate and manage srclight database files on persistent storage."""

    def __init__(self, storage_root: Path):
        self.dbs_dir = storage_root / "srclight-dbs"

    def _repo_db_dir(self, repo_name: str) -> Path:
        """Path to a repo's srclight directory."""
        return self.dbs_dir / repo_name / ".srclight"

    def get_db_path(self, repo_name: str) -> Path | None:
        """Return path to srclight index.db, or None if not indexed."""
        db_file = self._repo_db_dir(repo_name) / "index.db"
        if db_file.exists():
            return db_file
        return None

    def has_embeddings(self, repo_name: str) -> bool:
        """Check if embedding files exist alongside the DB."""
        srclight_dir = self._repo_db_dir(repo_name)
        return (srclight_dir / "embeddings.npy").exists()

    def is_stale(self, repo_name: str, max_age_hours: int = 24) -> bool:
        """Check if the DB is older than max_age_hours."""
        db_path = self.get_db_path(repo_name)
        if db_path is None:
            return True
        age_hours = (time.time() - db_path.stat().st_mtime) / 3600
        return age_hours > max_age_hours

    def get_stale_db_path(self, repo_name: str) -> Path | None:
        """Find any existing DB for a repo (even if stale). For fallback use."""
        db_path = self.get_db_path(repo_name)
        if db_path is not None:
            return db_path

        # Check if there's a DB under a different directory structure
        repo_base = self.dbs_dir / repo_name
        if not repo_base.exists():
            return None

        # Walk to find any index.db
        for db_file in repo_base.rglob("index.db"):
            return db_file
        return None

    def db_age_hours(self, repo_name: str) -> float | None:
        """Return the age of the DB in hours, or None if no DB."""
        db_path = self.get_db_path(repo_name)
        if db_path is None:
            return None
        return (time.time() - db_path.stat().st_mtime) / 3600
