"""Export review findings as a clean markdown file for use in Claude sessions."""

from __future__ import annotations

from pathlib import Path

from pr_review.models import Finding, MergedReview


def export_review_markdown(
    review: MergedReview,
    repo: str,
    pr_number: int,
    output_path: Path,
) -> Path:
    """Write a markdown file with all findings, formatted for easy Claude consumption.

    The output is designed to be copy-pasted into a Claude session to get
    help addressing each issue.
    """
    lines = []

    lines.append(f"# PR Review Findings — {repo}#{pr_number}\n")
    lines.append(f"**Status:** {review.overall_event}")
    lines.append(f"**Total:** {review.stats.total_findings} findings")
    sev_parts = [f"{v} {k}" for k, v in sorted(review.stats.by_severity.items(), key=lambda x: -x[1])]
    if sev_parts:
        lines.append(f"**Breakdown:** {' | '.join(sev_parts)}")
    lines.append("")

    # Group by severity
    by_severity: dict[str, list[Finding]] = {}
    for f in review.findings:
        by_severity.setdefault(f.severity.value, []).append(f)

    for severity in ["critical", "high", "medium", "low", "info"]:
        findings = by_severity.get(severity, [])
        if not findings:
            continue

        lines.append(f"## {severity.upper()} ({len(findings)})\n")

        for f in findings:
            location = f"`{f.file}:{f.line}`" if f.line else f"`{f.file}`"
            lines.append(f"### {f.id}: {f.title}")
            lines.append(f"- **Location:** {location}")
            lines.append(f"- **Agent:** {f.source_agent}")
            lines.append(f"- **Confidence:** {f.confidence.value}")
            lines.append("")
            lines.append(f"{f.body}")

            if f.suggestion:
                lines.append("")
                lines.append("**Suggested fix:**")
                lines.append(f"```\n{f.suggestion}\n```")

            lines.append("")
            lines.append("---")
            lines.append("")

    # Add a prompt section at the bottom
    lines.append("## How to use this file\n")
    lines.append("Paste this into a Claude session along with your codebase context:")
    lines.append("")
    lines.append("```")
    lines.append(f"I have a PR review for {repo}#{pr_number} with the findings above.")
    lines.append("Help me address each issue. Start with the critical/high items.")
    lines.append("For each finding, show me the fix as a code diff.")
    lines.append("```")

    content = "\n".join(lines)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(content)
    return output_path
