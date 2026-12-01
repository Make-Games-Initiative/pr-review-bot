"""Application settings and per-repo review configuration."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings


class AppSettings(BaseSettings):
    """Environment-level settings loaded from env vars or .env file."""

    model_config = {"env_prefix": "", "env_file": ".env", "extra": "ignore"}

    github_webhook_secret: str = ""
    github_token: str = ""  # PAT fallback — leave empty when using GitHub App
    anthropic_api_key: str = ""
    worker_url: str = "http://localhost:8800"
    worker_token: str = ""  # must match WORKER_TOKEN on the GPU worker
    listen_host: str = "127.0.0.1"  # set LISTEN_HOST=0.0.0.0 inside a container
    listen_port: int = 8080
    storage_root: Path = Path("/data/pr-review")
    default_model: str = "sonnet"
    default_max_budget: float = 2.00
    claude_binary: str = "claude"
    gh_binary: str = "gh"

    # Tech debt tracker (empty = disabled)
    tech_debt_tracker_url: str = ""

    # GitHub App auth (preferred over PAT)
    github_app_id: int = 0
    github_app_private_key_path: str = ""  # path to .pem file
    github_app_installation_id: int = 0

    @property
    def use_github_app(self) -> bool:
        return bool(self.github_app_id and self.github_app_private_key_path)


DEFAULT_AGENTS = {
    "security": True,
    "testing": True,
    "blast_radius": True,
    "code_quality": True,
    "dependencies": True,
}


class RepoReviewConfig(BaseModel):
    """Per-repo .ai-review.yml configuration."""

    enabled: bool = True
    agents: dict[str, bool] = Field(default_factory=lambda: DEFAULT_AGENTS.copy())
    ignore_paths: list[str] = Field(default_factory=list)
    min_confidence: str = "medium"
    block_on_severity: str = "high"
    model: str = "sonnet"
    max_budget_per_review: float = 2.00


def load_repo_config(repo_path: Path) -> RepoReviewConfig:
    """Load .ai-review.yml from a repo root. Returns defaults if not found."""
    config_file = repo_path / ".ai-review.yml"
    if not config_file.exists():
        return RepoReviewConfig()

    with open(config_file) as f:
        data = yaml.safe_load(f) or {}

    # Merge agents with defaults so missing keys get True
    if "agents" in data:
        merged_agents = DEFAULT_AGENTS.copy()
        merged_agents.update(data["agents"])
        data["agents"] = merged_agents

    return RepoReviewConfig(**data)
