"""Tests for retry and fallback logic."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from pr_review.indexing.db_manager import DBManager
from pr_review.indexing.worker_client import IndexResult, WorkerClient
from pr_review.orchestrator.retry import IndexStrategy, index_with_fallback


@pytest.fixture
def mock_worker():
    return AsyncMock(spec=WorkerClient)


@pytest.fixture
def mock_db_manager(tmp_path: Path):
    manager = MagicMock(spec=DBManager)
    # Default: no DB exists
    manager.get_db_path.return_value = None
    manager.get_stale_db_path.return_value = None
    manager.db_age_hours.return_value = None
    return manager


class TestIndexWithFallback:
    async def test_fresh_db_on_first_try(self, mock_worker, mock_db_manager, tmp_path):
        db_path = tmp_path / "index.db"
        db_path.touch()
        mock_worker.request_index.return_value = IndexResult(
            status="completed", repo_name="org/repo", branch="main",
            files_indexed=100, symbols_extracted=500,
        )
        mock_db_manager.get_db_path.return_value = db_path

        strategy, path = await index_with_fallback(
            mock_worker, mock_db_manager, "https://github.com/org/repo.git",
            "main", "org/repo", max_retries=1,
        )

        assert strategy == IndexStrategy.FRESH_DB
        assert path == db_path
        assert mock_worker.request_index.call_count == 1

    async def test_stale_fallback_after_retries(self, mock_worker, mock_db_manager, tmp_path):
        mock_worker.request_index.side_effect = ConnectionError("worker down")
        stale_path = tmp_path / "stale.db"
        stale_path.touch()
        mock_db_manager.get_stale_db_path.return_value = stale_path
        mock_db_manager.db_age_hours.return_value = 48.0

        strategy, path = await index_with_fallback(
            mock_worker, mock_db_manager, "https://github.com/org/repo.git",
            "feature", "org/repo", max_retries=2,
        )

        assert strategy == IndexStrategy.STALE_DB
        assert path == stale_path
        assert mock_worker.request_index.call_count == 2

    async def test_no_db_fallback(self, mock_worker, mock_db_manager):
        mock_worker.request_index.side_effect = ConnectionError("worker down")

        strategy, path = await index_with_fallback(
            mock_worker, mock_db_manager, "https://github.com/org/repo.git",
            "feature", "org/repo", max_retries=1,
        )

        assert strategy == IndexStrategy.NO_DB
        assert path is None

    async def test_retries_on_worker_failure_status(self, mock_worker, mock_db_manager):
        mock_worker.request_index.return_value = IndexResult(
            status="failed", repo_name="org/repo", branch="main",
            error="disk full",
        )

        strategy, _ = await index_with_fallback(
            mock_worker, mock_db_manager, "https://github.com/org/repo.git",
            "main", "org/repo", max_retries=1,
        )

        assert strategy == IndexStrategy.NO_DB
