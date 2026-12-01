"""Tests for GitHub review posting."""

from pr_review.github.review_poster import ReviewPoster
from pr_review.models import (
    Confidence,
    Finding,
    InlineComment,
    MergedReview,
    ReviewStats,
    Severity,
)


class TestReviewPoster:
    def test_build_payload_comment(self):
        poster = ReviewPoster()
        review = MergedReview(
            overall_event="COMMENT",
            summary_body="All looks good with minor suggestions.",
            inline_comments=[
                InlineComment(path="src/main.py", line=10, body="Consider using pathlib here."),
                InlineComment(path="src/main.py", line=25, body="Missing type hint."),
            ],
            findings=[],
            stats=ReviewStats(total_findings=2, by_severity={"low": 2}, agents_run=["python_master"]),
        )

        payload = poster._build_payload(review)
        assert payload["event"] == "COMMENT"
        assert payload["body"] == "All looks good with minor suggestions."
        assert len(payload["comments"]) == 2
        assert payload["comments"][0]["path"] == "src/main.py"
        assert payload["comments"][0]["line"] == 10

    def test_build_payload_request_changes(self):
        poster = ReviewPoster()
        review = MergedReview(
            overall_event="REQUEST_CHANGES",
            summary_body="Critical security issue found.",
            inline_comments=[],
            findings=[],
            stats=ReviewStats(total_findings=1, by_severity={"critical": 1}, agents_run=["security"]),
        )

        payload = poster._build_payload(review)
        assert payload["event"] == "REQUEST_CHANGES"

    def test_format_finding_body(self):
        poster = ReviewPoster()
        finding = Finding(
            id="ANO-001",
            source_agent="security_agent",
            severity=Severity.HIGH,
            confidence=Confidence.HIGH,
            file="src/api.py",
            line=42,
            title="SQL Injection Risk",
            body="User input is interpolated directly into the query string.",
            suggestion="cursor.execute('SELECT * FROM users WHERE id = ?', (user_id,))",
        )

        body = poster.format_finding_body(finding)
        assert "[HIGH]" in body
        assert "high confidence" in body
        assert "SQL Injection Risk" in body
        assert "```suggestion" in body
        assert "security_agent" in body
