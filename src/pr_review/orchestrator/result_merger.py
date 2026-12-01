"""Merge findings from all agents/masters, deduplicate, and format for GitHub."""

from __future__ import annotations

import fnmatch
import logging
from collections import Counter

from pr_review.github.review_poster import ReviewPoster
from pr_review.models import (
    Confidence,
    Finding,
    InlineComment,
    MergedReview,
    ReviewResult,
    ReviewStats,
    Severity,
)
from pr_review.orchestrator.diff_parser import FileDiff

logger = logging.getLogger(__name__)


class ResultMerger:
    """Merge and format review results for GitHub posting."""

    def __init__(self, poster: ReviewPoster | None = None):
        self.poster = poster or ReviewPoster()

    def merge(
        self,
        master_results: list[ReviewResult],
        crosscut_result: ReviewResult | None,
        block_on_severity: str = "high",
        min_confidence: str = "medium",
        ignore_paths: list[str] | None = None,
        diff_files: list[FileDiff] | None = None,
    ) -> MergedReview:
        """Merge all review results into a single GitHub review."""
        # Collect all findings
        all_findings: list[Finding] = []
        all_results = list(master_results)
        if crosscut_result:
            all_results.append(crosscut_result)

        for result in all_results:
            all_findings.extend(result.findings)

        # Filter
        findings = self._filter_confidence(all_findings, min_confidence)
        findings = self._filter_ignore_paths(findings, ignore_paths or [])

        # Deduplicate
        findings = self._deduplicate(findings)

        # Sort by severity (critical first)
        findings.sort(key=lambda f: Severity.rank(f.severity), reverse=True)

        # Determine event
        overall_event = self._determine_event(findings, block_on_severity)

        # Build inline comments
        inline_comments = self._build_inline_comments(findings, diff_files)

        # Build summary
        stats = self._build_stats(all_results, findings)
        summary = self._build_summary(findings, stats, overall_event)

        return MergedReview(
            overall_event=overall_event,
            summary_body=summary,
            inline_comments=inline_comments,
            findings=findings,
            stats=stats,
        )

    def _filter_confidence(
        self, findings: list[Finding], min_confidence: str
    ) -> list[Finding]:
        """Filter out findings below the minimum confidence level."""
        min_rank = Confidence.rank(Confidence(min_confidence))
        return [f for f in findings if Confidence.rank(f.confidence) >= min_rank]

    def _filter_ignore_paths(
        self, findings: list[Finding], ignore_paths: list[str]
    ) -> list[Finding]:
        """Filter out findings in ignored paths."""
        if not ignore_paths:
            return findings
        return [
            f for f in findings
            if not any(fnmatch.fnmatch(f.file, pattern) for pattern in ignore_paths)
        ]

    def _deduplicate(self, findings: list[Finding]) -> list[Finding]:
        """Remove duplicate findings (same file+line+similar title)."""
        seen: dict[str, Finding] = {}
        for f in findings:
            key = f"{f.file}:{f.line}:{f.title[:40].lower()}"
            if key in seen:
                # Keep the higher severity version
                existing = seen[key]
                if Severity.rank(f.severity) > Severity.rank(existing.severity):
                    seen[key] = f
            else:
                seen[key] = f
        return list(seen.values())

    def _determine_event(self, findings: list[Finding], block_on_severity: str) -> str:
        """Determine COMMENT vs REQUEST_CHANGES based on severity threshold."""
        if not findings:
            return "COMMENT"

        threshold = Severity(block_on_severity)
        max_severity = max(findings, key=lambda f: Severity.rank(f.severity)).severity

        if max_severity >= threshold:
            return "REQUEST_CHANGES"
        return "COMMENT"

    def _build_inline_comments(
        self, findings: list[Finding], diff_files: list[FileDiff] | None
    ) -> list[InlineComment]:
        """Map findings to inline PR comments on diff lines."""
        comments = []
        for f in findings:
            if f.line is None:
                continue  # No line number — goes in summary only

            # Verify the line is within the diff (if diff info available)
            if diff_files:
                in_diff = any(
                    d.new_path == f.file and d.lines_in_diff(f.line)
                    for d in diff_files
                )
                if not in_diff:
                    continue  # Line not in diff — goes in summary only

            body = self.poster.format_finding_body(f)
            comments.append(InlineComment(path=f.file, line=f.line, body=body))

        return comments

    def _build_stats(
        self, results: list[ReviewResult], findings: list[Finding]
    ) -> ReviewStats:
        """Build review statistics."""
        severity_counts = Counter(f.severity.value for f in findings)
        total_cost = sum(r.raw_cost_usd or 0.0 for r in results)
        total_duration = sum(r.duration_seconds or 0.0 for r in results)
        agents = [r.agent_name for r in results]
        fallbacks = [r.fallback_used for r in results if r.fallback_used]

        return ReviewStats(
            total_findings=len(findings),
            by_severity=dict(severity_counts),
            agents_run=agents,
            total_cost_usd=total_cost,
            total_duration_seconds=total_duration,
            fallbacks_used=fallbacks,
        )

    def _build_summary(
        self, findings: list[Finding], stats: ReviewStats, event: str
    ) -> str:
        """Build the markdown summary body for the review."""
        parts = []

        if event == "REQUEST_CHANGES":
            parts.append("## Automated Review — Changes Requested\n")
        else:
            parts.append("## Automated Review\n")

        # Separate questions from findings
        questions = [f for f in findings if "[HUMAN_INPUT" in f.body or f.title.endswith("?")]
        issues = [f for f in findings if f not in questions]

        # Stats
        parts.append(f"**{len(issues)} issue(s)** and **{len(questions)} question(s)** across {len(stats.agents_run)} agent(s)")
        if stats.by_severity:
            severity_parts = []
            for sev in ["critical", "high", "medium", "low", "info"]:
                count = stats.by_severity.get(sev, 0)
                if count:
                    severity_parts.append(f"{count} {sev}")
            parts.append(" | ".join(severity_parts))
        parts.append("")

        # Fallback warnings
        if stats.fallbacks_used:
            parts.append("> **Note:** This review ran in degraded mode. "
                        f"Fallbacks used: {', '.join(stats.fallbacks_used)}\n")

        # Questions section
        if questions:
            parts.append("### Questions for the Author\n")
            parts.append("The following items need your input before this review can be finalized:\n")
            for q in questions:
                location = f"`{q.file}:{q.line}`" if q.line else f"`{q.file}`"
                parts.append(f"- **{q.title}** ({location})")
            parts.append("")

        # Findings not on diff lines (summary-only)
        summary_findings = [f for f in issues if f.line is None]
        if summary_findings:
            parts.append("### Additional Findings\n")
            for f in summary_findings:
                parts.append(f"- **[{f.severity.value.upper()}]** {f.file}: {f.title}")
                parts.append(f"  {f.body[:200]}")
            parts.append("")

        parts.append(f"\n_Cost: ${stats.total_cost_usd:.2f} | Duration: {stats.total_duration_seconds:.0f}s_")
        return "\n".join(parts)
