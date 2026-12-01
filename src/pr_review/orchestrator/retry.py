"""Exponential backoff retry logic with srclight DB fallback."""

from __future__ import annotations

import asyncio
import logging
from enum import Enum
from pathlib import Path

from pr_review.indexing.db_manager import DBManager
from pr_review.indexing.worker_client import WorkerClient

logger = logging.getLogger(__name__)

RETRY_DELAYS = [5, 10, 20, 40, 80]  # seconds


class IndexStrategy(str, Enum):
    FRESH_DB = "fresh_db"
    STALE_DB = "stale_db"
    NO_DB = "no_db"


async def index_with_fallback(
    worker_client: WorkerClient,
    db_manager: DBManager,
    repo_url: str,
    branch: str,
    repo_name: str,
    max_retries: int = 5,
) -> tuple[IndexStrategy, Path | None]:
    """Try to get a fresh srclight index. Fall back gracefully.

    Retry sequence:
        1. Request fresh index from GPU worker (up to max_retries with exponential backoff)
        2. If all retries fail, use stale DB if one exists for this repo
        3. If no DB at all, return NO_DB (caller should use grep/Read/Glob only)

    Returns:
        (strategy, db_path) — db_path is None when strategy is NO_DB.
    """
    delays = RETRY_DELAYS[:max_retries]

    for attempt, delay in enumerate(delays, 1):
        try:
            result = await worker_client.request_index(repo_url, branch, repo_name)
            if result.status == "completed":
                db_path = db_manager.get_db_path(repo_name)
                if db_path:
                    logger.info(
                        "Fresh index ready: %s (%d files, %d symbols)",
                        repo_name, result.files_indexed, result.symbols_extracted,
                    )
                    return IndexStrategy.FRESH_DB, db_path
                else:
                    logger.warning("Worker reported success but DB not found locally")
            else:
                logger.warning("Worker returned status=%s: %s", result.status, result.error)
        except Exception as e:
            logger.warning(
                "Index attempt %d/%d failed for %s: %s",
                attempt, max_retries, repo_name, e,
            )

        if attempt < max_retries:
            logger.info("Retrying in %ds...", delay)
            await asyncio.sleep(delay)

    # Fallback: stale DB
    stale_path = db_manager.get_stale_db_path(repo_name)
    if stale_path:
        age = db_manager.db_age_hours(repo_name)
        logger.warning(
            "Using stale srclight DB for %s (%.1f hours old)", repo_name, age or 0
        )
        return IndexStrategy.STALE_DB, stale_path

    # Fallback: no DB at all
    logger.warning("No srclight DB available for %s — falling back to grep", repo_name)
    return IndexStrategy.NO_DB, None
