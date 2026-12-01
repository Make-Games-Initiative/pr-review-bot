"""Tests for result merging logic."""

from pr_review.models import Confidence, Finding, ReviewResult, Severity
from pr_review.orchestrator.result_merger import ResultMerger


def _finding(
    id: str = "F-001",
    severity: str = "medium",
    confidence: str = "high",
    file: str = "src/main.py",
    line: int | None = 10,
    title: str = "Test finding",
    body: str = "Description",
    agent: str = "test_agent",
) -> Finding:
    return Finding(
        id=id,
        source_agent=agent,
        severity=Severity(severity),
        confidence=Confidence(confidence),
        file=file,
        line=line,
        title=title,
        body=body,
    )


def _result(findings: list[Finding], agent: str = "test") -> ReviewResult:
    return ReviewResult(agent_name=agent, findings=findings, raw_cost_usd=0.05, duration_seconds=10)


class TestResultMerger:
    def setup_method(self):
        self.merger = ResultMerger()

    def test_empty_results(self):
        merged = self.merger.merge([], None)
        assert merged.overall_event == "COMMENT"
        assert merged.stats.total_findings == 0

    def test_single_finding(self):
        f = _finding()
        merged = self.merger.merge([_result([f])], None)
        assert merged.stats.total_findings == 1
        assert merged.findings[0].id == "F-001"

    def test_deduplication_same_file_line_title(self):
        f1 = _finding(id="A-001", severity="low", title="Duplicate issue")
        f2 = _finding(id="B-001", severity="high", title="Duplicate issue")
        merged = self.merger.merge([_result([f1]), _result([f2])], None)
        # Should keep the higher severity one
        assert merged.stats.total_findings == 1
        assert merged.findings[0].severity == Severity.HIGH

    def test_request_changes_on_high_severity(self):
        f = _finding(severity="high")
        merged = self.merger.merge(
            [_result([f])], None, block_on_severity="high"
        )
        assert merged.overall_event == "REQUEST_CHANGES"

    def test_comment_on_low_severity(self):
        f = _finding(severity="low")
        merged = self.merger.merge(
            [_result([f])], None, block_on_severity="high"
        )
        assert merged.overall_event == "COMMENT"

    def test_critical_always_blocks(self):
        f = _finding(severity="critical")
        merged = self.merger.merge(
            [_result([f])], None, block_on_severity="critical"
        )
        assert merged.overall_event == "REQUEST_CHANGES"

    def test_confidence_filtering(self):
        f_high = _finding(id="H-001", confidence="high")
        f_low = _finding(id="L-001", confidence="low")
        merged = self.merger.merge(
            [_result([f_high, f_low])], None, min_confidence="medium"
        )
        assert merged.stats.total_findings == 1
        assert merged.findings[0].id == "H-001"

    def test_ignore_paths(self):
        f1 = _finding(id="F-001", file="src/main.py")
        f2 = _finding(id="F-002", file="docs/README.md")
        merged = self.merger.merge(
            [_result([f1, f2])], None, ignore_paths=["docs/**"]
        )
        assert merged.stats.total_findings == 1
        assert merged.findings[0].file == "src/main.py"

    def test_sorted_by_severity(self):
        f_low = _finding(id="L-001", severity="low", title="Low issue", line=1)
        f_crit = _finding(id="C-001", severity="critical", title="Critical issue", line=2)
        f_med = _finding(id="M-001", severity="medium", title="Medium issue", line=3)
        merged = self.merger.merge([_result([f_low, f_crit, f_med])], None)
        assert merged.findings[0].severity == Severity.CRITICAL
        assert merged.findings[1].severity == Severity.MEDIUM
        assert merged.findings[2].severity == Severity.LOW

    def test_stats_aggregation(self):
        f1 = _finding(severity="high")
        f2 = _finding(severity="low", title="Other", line=20)
        r1 = ReviewResult(agent_name="master_a", findings=[f1], raw_cost_usd=0.10, duration_seconds=30)
        r2 = ReviewResult(agent_name="master_b", findings=[f2], raw_cost_usd=0.05, duration_seconds=15)
        merged = self.merger.merge([r1, r2], None)
        assert abs(merged.stats.total_cost_usd - 0.15) < 0.001
        assert merged.stats.total_duration_seconds == 45
        assert "master_a" in merged.stats.agents_run
        assert "master_b" in merged.stats.agents_run

    def test_crosscut_results_merged(self):
        master_f = _finding(id="M-001", agent="python_master")
        crosscut_f = _finding(id="SEC-001", agent="security_agent", title="Security issue", line=20)
        merged = self.merger.merge(
            [_result([master_f], "python_master")],
            _result([crosscut_f], "crosscut"),
        )
        assert merged.stats.total_findings == 2
        agents = [f.source_agent for f in merged.findings]
        assert "python_master" in agents
        assert "security_agent" in agents

    def test_summary_contains_stats(self):
        f = _finding(severity="medium")
        merged = self.merger.merge([_result([f])], None)
        assert "1 issue(s)" in merged.summary_body
        assert "medium" in merged.summary_body.lower()

    def test_summary_separates_questions(self):
        issue = _finding(id="SEC-001", title="SQL injection risk", body="Bad query")
        question = _finding(
            id="HI-001", title="Is this intentional?", severity="info",
            body="[HUMAN_INPUT id=HI-001 source=main.py:10] Why is auth disabled? [/HUMAN_INPUT]",
            line=20,
        )
        merged = self.merger.merge([_result([issue, question])], None)
        assert "1 issue(s)" in merged.summary_body
        assert "1 question(s)" in merged.summary_body
        assert "Questions for the Author" in merged.summary_body
