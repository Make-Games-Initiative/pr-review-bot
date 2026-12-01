"""HTTP client for the tech debt tracker — sends medium/low findings and merge notifications."""

from __future__ import annotations

import logging

import httpx

from pr_review.models import Finding, Severity

logger = logging.getLogger(__name__)


class TechDebtClient:
    """Sends findings and merge events to the tech debt tracker API."""

    def __init__(self, tracker_url: str, timeout: float = 30):
        self.tracker_url = tracker_url.rstrip("/")
        self.timeout = timeout

    async def send_findings(
        self,
        repo: str,
        pr_number: int,
        pr_author: str,
        head_sha: str,
        review_id: str,
        findings: list[Finding],
    ) -> dict:
        """POST medium/low findings to the tech debt tracker.

        Filters to medium/low only — critical/high stay as PR blockers.
        """
        debt_findings = [
            f for f in findings
            if f.severity in (Severity.MEDIUM, Severity.LOW)
        ]

        if not debt_findings:
            logger.debug("No medium/low findings to send to tech debt tracker")
            return {"ingested": 0, "duplicates_skipped": 0}

        payload = {
            "repo": repo,
            "pr_number": pr_number,
            "pr_author": pr_author,
            "head_sha": head_sha,
            "review_id": review_id,
            "findings": [
                {
                    "id": f.id,
                    "source_agent": f.source_agent,
                    "severity": f.severity.value,
                    "confidence": f.confidence.value,
                    "file": f.file,
                    "line": f.line,
                    "end_line": f.end_line,
                    "title": f.title,
                    "body": f.body,
                    "suggestion": f.suggestion,
                }
                for f in debt_findings
            ],
        }

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(f"{self.tracker_url}/api/findings", json=payload)
            response.raise_for_status()
            result = response.json()

        logger.info(
            "Tech debt: ingested %d, skipped %d duplicates for %s PR #%d",
            result.get("ingested", 0), result.get("duplicates_skipped", 0),
            repo, pr_number,
        )
        return result

    async def notify_merge(
        self, repo: str, pr_number: int, merge_sha: str, merged_by: str
    ) -> dict:
        """Notify the tech debt tracker that a PR merged to main."""
        payload = {
            "repo": repo,
            "pr_number": pr_number,
            "merge_sha": merge_sha,
            "merged_by": merged_by,
        }

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(f"{self.tracker_url}/api/merge", json=payload)
            response.raise_for_status()
            result = response.json()

        logger.info("Tech debt: merge notification sent for %s PR #%d", repo, pr_number)
        return result
