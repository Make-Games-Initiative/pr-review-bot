"""Post formal GitHub PR reviews with inline comments."""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
from pathlib import Path

from pr_review.models import MergedReview

logger = logging.getLogger(__name__)


class GitHubAPIError(RuntimeError):
    """Raised when gh api returns a non-zero exit. Holds status code if parseable."""

    def __init__(self, endpoint: str, stderr: str, status_code: int | None = None):
        self.endpoint = endpoint
        self.stderr = stderr
        self.status_code = status_code
        super().__init__(f"Failed to post to {endpoint} (HTTP {status_code}): {stderr}")


class ReviewPoster:
    """Post reviews to GitHub using the gh CLI."""

    def __init__(self, gh_binary: str = "gh"):
        self.gh = gh_binary

    MAX_COMMENTS_PER_REVIEW = 25  # GitHub silently fails or 502s above ~50
    INLINE_COMMENT_DELAY_SECONDS = 1.0  # Throttle to avoid "submitted too quickly" 422s
    INLINE_COMMENT_MAX_RETRIES = 4  # On "submitted too quickly", back off and retry

    async def post_review(
        self,
        repo_full_name: str,
        pr_number: int,
        review: MergedReview,
    ) -> str:
        """Post a formal GitHub PR review. Returns the review URL.

        If there are more than MAX_COMMENTS_PER_REVIEW inline comments,
        the first batch goes with the review, and the rest are posted as
        individual PR comments.
        """
        payload = self._build_payload(review)
        all_comments = payload.pop("comments", [])

        # First batch: post with the review itself
        first_batch = all_comments[:self.MAX_COMMENTS_PER_REVIEW]
        remaining = all_comments[self.MAX_COMMENTS_PER_REVIEW:]
        payload["comments"] = first_batch

        logger.info(
            "Posting review with %d inline comments (%d overflow)",
            len(first_batch), len(remaining),
        )

        reviews_endpoint = f"repos/{repo_full_name}/pulls/{pr_number}/reviews"
        try:
            review_url = await self._post_api(reviews_endpoint, payload)
            inline_to_retry = remaining
        except GitHubAPIError as e:
            if e.status_code != 422:
                raise
            # Atomic rejection. Causes are usually (a) a bad inline comment
            # (line not in diff) or (b) an illegal event — REQUEST_CHANGES /
            # APPROVE on your own PR. Handle both: drop comments and, if the
            # error looks like a self-review, downgrade to COMMENT.
            dump_path = self._dump_payload(payload, pr_number)
            fallback_payload = dict(payload)
            fallback_payload["comments"] = []
            if self._is_self_review_error(e) and fallback_payload.get("event") != "COMMENT":
                original_event = fallback_payload.get("event")
                fallback_payload["event"] = "COMMENT"
                logger.warning(
                    "Self-review detected: downgrading event %s → COMMENT. "
                    "Payload dumped to %s. Full error: %s",
                    original_event, dump_path, e.stderr,
                )
            else:
                logger.warning(
                    "Review POST got 422; retrying without inline comments. "
                    "Payload dumped to %s. Full error: %s",
                    dump_path, e.stderr,
                )
            review_url = await self._post_api(reviews_endpoint, fallback_payload)
            inline_to_retry = first_batch + remaining

        # Post any remaining/rejected inline comments one-by-one so a single
        # bad one no longer kills the whole batch.
        if inline_to_retry:
            head_sha = await self._get_pr_head_sha(repo_full_name, pr_number)
            comments_endpoint = f"repos/{repo_full_name}/pulls/{pr_number}/comments"
            failed = 0
            for i, comment in enumerate(inline_to_retry):
                logger.info("Posting inline comment %d/%d", i + 1, len(inline_to_retry))
                body = {
                    "path": comment["path"],
                    "line": comment["line"],
                    "side": comment.get("side", "RIGHT"),
                    "body": comment["body"],
                    "commit_id": head_sha,
                }
                try:
                    await self._post_inline_with_backoff(comments_endpoint, body)
                except GitHubAPIError as e:
                    failed += 1
                    logger.warning(
                        "Inline comment %d failed (line %s in %s): HTTP %s %s",
                        i + 1, comment.get("line"), comment.get("path"),
                        e.status_code, e.stderr[:300],
                    )
                # Throttle between posts to avoid GitHub's abuse-prevention limit.
                if i < len(inline_to_retry) - 1:
                    await asyncio.sleep(self.INLINE_COMMENT_DELAY_SECONDS)
            if failed:
                logger.warning("%d/%d inline comments failed to post", failed, len(inline_to_retry))

        return review_url

    async def _post_inline_with_backoff(self, endpoint: str, body: dict) -> str:
        """POST an inline comment, retrying with exponential backoff on the
        "was submitted too quickly" secondary rate limit."""
        delay = 5.0
        for attempt in range(self.INLINE_COMMENT_MAX_RETRIES):
            try:
                return await self._post_api(endpoint, body)
            except GitHubAPIError as e:
                is_last = attempt == self.INLINE_COMMENT_MAX_RETRIES - 1
                if is_last or not self._is_secondary_rate_limit(e):
                    raise
                logger.info(
                    "Secondary rate limit hit; sleeping %.0fs before retry (attempt %d/%d)",
                    delay, attempt + 1, self.INLINE_COMMENT_MAX_RETRIES,
                )
                await asyncio.sleep(delay)
                delay *= 2
        # Unreachable: loop either returns or raises.
        return ""

    @staticmethod
    def _is_secondary_rate_limit(e: GitHubAPIError) -> bool:
        """GitHub's abuse-prevention 422 on rapid per-comment POSTs."""
        msg = e.stderr.lower()
        return "submitted too quickly" in msg or "abuse" in msg or "secondary rate" in msg

    @staticmethod
    def _is_self_review_error(e: GitHubAPIError) -> bool:
        """GitHub rejects APPROVE/REQUEST_CHANGES on the caller's own PR."""
        msg = e.stderr.lower()
        return "own pull request" in msg or "own pull_request" in msg

    @staticmethod
    def _dump_payload(payload: dict, pr_number: int) -> Path:
        """Write the failing payload to a tmp file for debugging."""
        fd = tempfile.NamedTemporaryFile(
            prefix=f"pr-review-{pr_number}-payload-",
            suffix=".json",
            delete=False,
            mode="w",
        )
        json.dump(payload, fd, indent=2, default=str)
        fd.close()
        return Path(fd.name)

    async def _post_api(self, endpoint: str, payload: dict) -> str:
        """Post to GitHub API via gh CLI. Returns html_url if present."""
        proc = await asyncio.create_subprocess_exec(
            self.gh, "api", endpoint,
            "--method", "POST",
            "--input", "-",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate(input=json.dumps(payload).encode())

        if proc.returncode != 0:
            stderr_text = stderr.decode().strip()
            stdout_text = stdout.decode().strip()
            # gh surfaces errors like "gh: Unprocessable Entity (HTTP 422)".
            # Extract the status code so callers can branch on it.
            status_code: int | None = None
            import re
            m = re.search(r"HTTP (\d+)", stderr_text)
            if m:
                status_code = int(m.group(1))
            # gh writes the GitHub response body to stdout on error. Merge
            # both so the caller sees the actual validation details.
            combined = stderr_text
            if stdout_text:
                combined = f"{stderr_text}\nResponse body: {stdout_text}"
            raise GitHubAPIError(endpoint, combined, status_code)

        try:
            result = json.loads(stdout.decode())
            url = result.get("html_url", "")
            if url:
                logger.info("Posted: %s", url)
            return url
        except json.JSONDecodeError:
            return ""

    async def _get_pr_head_sha(self, repo_full_name: str, pr_number: int) -> str:
        """Get the HEAD commit SHA for a PR (needed for individual comments)."""
        proc = await asyncio.create_subprocess_exec(
            self.gh, "pr", "view", str(pr_number),
            "--repo", repo_full_name,
            "--json", "headRefOid",
            "--jq", ".headRefOid",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await proc.communicate()
        return stdout.decode().strip()

    def _build_payload(self, review: MergedReview) -> dict:
        """Build the GitHub review API payload."""
        comments = []
        for c in review.inline_comments:
            comment: dict = {
                "path": c.path,
                "line": c.line,
                "body": c.body,
            }
            if c.side:
                comment["side"] = c.side
            comments.append(comment)

        return {
            "event": review.overall_event,
            "body": review.summary_body,
            "comments": comments,
        }

    def format_finding_body(self, finding) -> str:
        """Format a single finding as a GitHub inline comment body."""
        is_question = "[HUMAN_INPUT" in finding.body or finding.title.endswith("?")

        parts = []

        if is_question:
            # Format as a question to the PR author
            parts.append(f"**[QUESTION]** {finding.title}")
            parts.append("")
            # Strip the [HUMAN_INPUT ...] tags for cleaner display but keep the content
            body = finding.body
            body = _strip_tag_wrappers(body, "HUMAN_INPUT")
            parts.append(body)
        else:
            # Standard finding format
            severity_label = {
                "critical": "CRITICAL",
                "high": "HIGH",
                "medium": "MEDIUM",
                "low": "LOW",
                "info": "INFO",
            }
            badge = severity_label.get(finding.severity.value, finding.severity.value.upper())
            parts.append(f"**[{badge}]** [{finding.confidence.value} confidence] {finding.title}")
            parts.append("")
            # Clean up ANOMALY tags for display
            body = _strip_tag_wrappers(finding.body, "ANOMALY")
            parts.append(body)

        if finding.suggestion:
            parts.append("")
            parts.append("**Suggestion:**")
            parts.append(f"```suggestion\n{finding.suggestion}\n```")

        parts.append("")
        parts.append(f"_Source: {finding.source_agent}_")

        return "\n".join(parts)


def _strip_tag_wrappers(text: str, tag_type: str) -> str:
    """Remove [TAG_TYPE id=... source=...] and [/TAG_TYPE] wrappers but keep inner content."""
    import re
    # Remove opening tags: [ANOMALY id=ANO-001 source=file.py:42]
    text = re.sub(rf"\[{tag_type}\s+[^\]]*\]\s*", "", text)
    # Remove closing tags: [/ANOMALY]
    text = re.sub(rf"\[/{tag_type}\]\s*", "", text)
    return text.strip()
