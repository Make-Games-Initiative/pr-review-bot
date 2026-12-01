"""Load .ai-review.yml from a repository."""

from __future__ import annotations

from pathlib import Path

from pr_review.config import RepoReviewConfig, load_repo_config


async def load_review_config(repo_path: Path) -> RepoReviewConfig:
    """Load .ai-review.yml from repo root. Returns defaults if not found."""
    return load_repo_config(repo_path)
