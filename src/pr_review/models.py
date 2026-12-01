"""Shared data models for the PR review system."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class Severity(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"

    @classmethod
    def rank(cls, severity: Severity) -> int:
        return {cls.CRITICAL: 4, cls.HIGH: 3, cls.MEDIUM: 2, cls.LOW: 1, cls.INFO: 0}[severity]

    def __ge__(self, other: Severity) -> bool:
        return self.rank(self) >= self.rank(other)

    def __gt__(self, other: Severity) -> bool:
        return self.rank(self) > self.rank(other)

    def __le__(self, other: Severity) -> bool:
        return self.rank(self) <= self.rank(other)

    def __lt__(self, other: Severity) -> bool:
        return self.rank(self) < self.rank(other)


class Confidence(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"

    @classmethod
    def rank(cls, confidence: Confidence) -> int:
        return {cls.HIGH: 2, cls.MEDIUM: 1, cls.LOW: 0}[confidence]

    def __ge__(self, other: Confidence) -> bool:
        return self.rank(self) >= self.rank(other)

    def __gt__(self, other: Confidence) -> bool:
        return self.rank(self) > self.rank(other)

    def __le__(self, other: Confidence) -> bool:
        return self.rank(self) <= self.rank(other)

    def __lt__(self, other: Confidence) -> bool:
        return self.rank(self) < self.rank(other)


class Finding(BaseModel):
    """A single review finding from any agent or master."""

    id: str
    source_agent: str
    severity: Severity
    confidence: Confidence
    file: str
    line: int | None = None
    end_line: int | None = None
    title: str
    body: str
    suggestion: str | None = None


class ReviewResult(BaseModel):
    """Aggregated result from one Claude Code subprocess."""

    agent_name: str
    findings: list[Finding] = Field(default_factory=list)
    raw_cost_usd: float | None = None
    duration_seconds: float | None = None
    fallback_used: str | None = None  # "stale_db", "no_db", or None


class InlineComment(BaseModel):
    """A single inline comment on a PR diff."""

    path: str
    line: int
    side: str = "RIGHT"
    body: str


class ReviewStats(BaseModel):
    """Statistics for a merged review."""

    total_findings: int
    by_severity: dict[str, int] = Field(default_factory=dict)
    agents_run: list[str] = Field(default_factory=list)
    total_cost_usd: float = 0.0
    total_duration_seconds: float = 0.0
    fallbacks_used: list[str] = Field(default_factory=list)


class MergedReview(BaseModel):
    """Final merged review ready for GitHub posting."""

    overall_event: str  # "COMMENT" or "REQUEST_CHANGES"
    summary_body: str
    inline_comments: list[InlineComment] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    stats: ReviewStats


# JSON schema passed to Claude Code via --json-schema for structured output.
MASTER_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "severity": {
                        "type": "string",
                        "enum": ["critical", "high", "medium", "low", "info"],
                    },
                    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                    "file": {"type": "string"},
                    "line": {"type": ["integer", "null"]},
                    "end_line": {"type": ["integer", "null"]},
                    "title": {"type": "string"},
                    "body": {"type": "string"},
                    "suggestion": {"type": ["string", "null"]},
                },
                "required": ["id", "severity", "confidence", "file", "title", "body"],
            },
        },
    },
    "required": ["findings"],
}
