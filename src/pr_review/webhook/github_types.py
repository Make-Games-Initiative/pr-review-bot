"""Pydantic models for GitHub webhook pull_request events."""

from __future__ import annotations

from pydantic import BaseModel, Field


class User(BaseModel):
    login: str
    id: int


class Repository(BaseModel):
    full_name: str
    clone_url: str
    default_branch: str = "main"
    private: bool = False


class Head(BaseModel):
    ref: str  # branch name
    sha: str
    repo: Repository | None = None


class Base(BaseModel):
    ref: str
    sha: str


class PullRequest(BaseModel):
    number: int
    title: str
    body: str | None = None
    user: User
    head: Head
    base: Base
    draft: bool = False
    merged: bool = False
    merged_at: str | None = None
    merged_by: User | None = None


class Installation(BaseModel):
    id: int
    node_id: str = ""


class PullRequestEvent(BaseModel):
    """GitHub pull_request webhook event payload."""

    action: str  # "opened", "synchronize", "closed", etc.
    number: int
    pull_request: PullRequest
    repository: Repository
    sender: User
    installation: Installation | None = None  # Present when sent via GitHub App

    @property
    def should_review(self) -> bool:
        """Only review on opened or synchronize (new push to PR)."""
        return self.action in ("opened", "synchronize")

    @property
    def is_merged(self) -> bool:
        """Check if this is a PR merge event."""
        return self.action == "closed" and self.pull_request.merged

    @property
    def repo_full_name(self) -> str:
        return self.repository.full_name

    @property
    def pr_number(self) -> int:
        return self.pull_request.number

    @property
    def head_branch(self) -> str:
        return self.pull_request.head.ref

    @property
    def head_sha(self) -> str:
        return self.pull_request.head.sha

    @property
    def base_branch(self) -> str:
        return self.pull_request.base.ref

    @property
    def clone_url(self) -> str:
        return self.repository.clone_url

    @property
    def pr_title(self) -> str:
        return self.pull_request.title

    @property
    def is_draft(self) -> bool:
        return self.pull_request.draft
