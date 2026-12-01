"""Tests for configuration loading."""

from pathlib import Path

import pytest
import yaml

from pr_review.config import DEFAULT_AGENTS, RepoReviewConfig, load_repo_config


class TestRepoReviewConfig:
    def test_defaults(self):
        config = RepoReviewConfig()
        assert config.enabled is True
        assert config.agents == DEFAULT_AGENTS
        assert config.min_confidence == "medium"
        assert config.block_on_severity == "high"
        assert config.model == "sonnet"

    def test_load_from_file(self, tmp_path: Path):
        config_data = {
            "enabled": True,
            "agents": {"security": True, "testing": False},
            "ignore_paths": ["docs/**"],
            "min_confidence": "high",
            "block_on_severity": "critical",
            "model": "opus",
            "max_budget_per_review": 5.00,
        }
        config_file = tmp_path / ".ai-review.yml"
        config_file.write_text(yaml.dump(config_data))

        config = load_repo_config(tmp_path)
        assert config.enabled is True
        assert config.agents["security"] is True
        assert config.agents["testing"] is False
        # Agents not specified should default to True
        assert config.agents["blast_radius"] is True
        assert config.min_confidence == "high"
        assert config.block_on_severity == "critical"
        assert config.model == "opus"
        assert config.max_budget_per_review == 5.00

    def test_load_missing_file_returns_defaults(self, tmp_path: Path):
        config = load_repo_config(tmp_path)
        assert config.enabled is True
        assert config.agents == DEFAULT_AGENTS

    def test_disabled_repo(self, tmp_path: Path):
        config_file = tmp_path / ".ai-review.yml"
        config_file.write_text("enabled: false\n")
        config = load_repo_config(tmp_path)
        assert config.enabled is False

    def test_empty_yaml_returns_defaults(self, tmp_path: Path):
        config_file = tmp_path / ".ai-review.yml"
        config_file.write_text("")
        config = load_repo_config(tmp_path)
        assert config.enabled is True

    def test_ignore_paths(self, tmp_path: Path):
        config_file = tmp_path / ".ai-review.yml"
        config_file.write_text('ignore_paths:\n  - "docs/**"\n  - "*.md"\n')
        config = load_repo_config(tmp_path)
        assert "docs/**" in config.ignore_paths
        assert "*.md" in config.ignore_paths
