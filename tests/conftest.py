"""Shared test fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture
def fixtures_dir() -> Path:
    return FIXTURES_DIR


@pytest.fixture
def sample_diff() -> str:
    return (FIXTURES_DIR / "sample_diff.patch").read_text()


@pytest.fixture
def sample_webhook() -> dict:
    import json
    return json.loads((FIXTURES_DIR / "sample_webhook.json").read_text())


@pytest.fixture
def sample_ai_review_yml() -> str:
    return (FIXTURES_DIR / "sample_ai_review.yml").read_text()
