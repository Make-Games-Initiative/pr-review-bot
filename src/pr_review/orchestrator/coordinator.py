"""Main review pipeline orchestrator."""

from __future__ import annotations

import logging
import uuid
from pathlib import Path

from pr_review.config import AppSettings
from pr_review.github.config_loader import load_review_config
from pr_review.github.repo_manager import RepoManager
from pr_review.github.review_poster import ReviewPoster
from pr_review.indexing.db_manager import DBManager
from pr_review.indexing.mcp_config import generate_mcp_config, write_mcp_config
from pr_review.indexing.worker_client import WorkerClient
from pr_review.orchestrator.crosscut_runner import CrossCutRunner
from pr_review.orchestrator.diff_parser import parse_diff
from pr_review.orchestrator.language_detect import detect_masters
from pr_review.orchestrator.master_runner import MasterRunner
from pr_review.orchestrator.result_merger import ResultMerger
from pr_review.orchestrator.retry import IndexStrategy, index_with_fallback
from pr_review.static_tools.runner import run_all_static_tools
from pr_review.webhook.github_types import PullRequestEvent

logger = logging.getLogger(__name__)


class ReviewCoordinator:
    """Orchestrates the full PR review pipeline."""

    def __init__(self, settings: AppSettings):
        self.settings = settings
        self.repo_manager = RepoManager(settings.storage_root, settings.gh_binary)
        self.worker_client = WorkerClient(settings.worker_url, token=settings.worker_token)
        self.db_manager = DBManager(settings.storage_root)
        self.master_runner = MasterRunner(settings)
        self.crosscut_runner = CrossCutRunner(settings)
        self.review_poster = ReviewPoster(settings.gh_binary)
        self.result_merger = ResultMerger(self.review_poster)

        # Tech debt tracker integration
        self._tech_debt_client = None
        if settings.tech_debt_tracker_url:
            from pr_review.integrations.tech_debt_client import TechDebtClient
            self._tech_debt_client = TechDebtClient(settings.tech_debt_tracker_url)

        # GitHub App auth (preferred over PAT)
        self._app_auth = None
        if settings.use_github_app:
            from pr_review.github.app_auth import GitHubAppAuth
            self._app_auth = GitHubAppAuth(
                app_id=settings.github_app_id,
                private_key_path=settings.github_app_private_key_path,
                installation_id=settings.github_app_installation_id or None,
            )

    async def _ensure_gh_token(self, installation_id: int | None = None) -> None:
        """Set GITHUB_TOKEN env var from GitHub App if configured."""
        import os
        if self._app_auth:
            token = await self._app_auth.get_installation_token(installation_id)
            os.environ["GITHUB_TOKEN"] = token
            logger.info("GitHub App token refreshed")

    async def review_pr(self, event: PullRequestEvent) -> str | None:
        """Run the full review pipeline for a PR.

        Returns the review URL if posted, or None if skipped.
        """
        review_id = str(uuid.uuid4())[:8]
        repo_name = event.repo_full_name
        pr_number = event.pr_number

        logger.info("[%s] Starting review for %s #%d", review_id, repo_name, pr_number)

        # 0. Refresh GitHub App token (gh CLI reads GITHUB_TOKEN env var)
        inst_id = event.installation.id if event.installation else None
        await self._ensure_gh_token(inst_id)

        # 1. Clone and load config
        repo_path = await self.repo_manager.ensure_clone(
            repo_name, event.clone_url, event.head_branch
        )
        config = await load_review_config(repo_path)

        if not config.enabled:
            logger.info("[%s] Review disabled for %s", review_id, repo_name)
            return None

        if event.is_draft:
            logger.info("[%s] Skipping draft PR %s #%d", review_id, repo_name, pr_number)
            return None

        # 2. Request indexing from GPU worker (with retry + fallback)
        strategy, db_path = await index_with_fallback(
            self.worker_client, self.db_manager,
            event.clone_url, event.head_branch, repo_name,
        )

        # 3. Fetch and parse the PR diff
        diff_text = await self.repo_manager.get_pr_diff(repo_name, pr_number)
        diffs = parse_diff(diff_text)

        if not diffs:
            logger.info("[%s] Empty diff for %s #%d", review_id, repo_name, pr_number)
            return None

        # 4. Detect languages and assign masters
        assignments = detect_masters(diffs)
        logger.info(
            "[%s] Detected masters: %s",
            review_id, [a.master_name for a in assignments],
        )

        # 5. Generate MCP config
        tmp_dir = self.settings.storage_root / "tmp" / review_id
        mcp_config_path = None
        if db_path:
            mcp_config = generate_mcp_config(srclight_db_path=db_path)
            mcp_config_path = write_mcp_config(mcp_config, output_dir=tmp_dir)

        # 6. Run static tools
        changed_files = [d.new_path for d in diffs if d.status != "deleted"]
        static_results = await run_all_static_tools(repo_path, changed_files)

        # 7. Budget allocation: 60% for masters, 40% for cross-cutting
        total_budget = config.max_budget_per_review
        master_budget = total_budget * 0.6
        crosscut_budget = total_budget * 0.4

        # 8. Spawn Language Masters in parallel
        master_results = await self.master_runner.run_all_masters(
            assignments=assignments,
            repo_path=repo_path,
            mcp_config_path=mcp_config_path,
            model=config.model,
            total_budget=master_budget,
        )

        # 9. Run cross-cutting agents (each as separate subprocess, in parallel)
        crosscut_results = await self.crosscut_runner.run_agents(
            repo_path=repo_path,
            diffs=diffs,
            mcp_config_path=mcp_config_path,
            enabled_agents=config.agents,
            static_results=static_results,
            model=config.model,
            max_budget=crosscut_budget,
        )

        # Tag fallback info
        all_results = master_results + crosscut_results
        if strategy == IndexStrategy.STALE_DB:
            for r in all_results:
                r.fallback_used = "stale_db"
        elif strategy == IndexStrategy.NO_DB:
            for r in all_results:
                r.fallback_used = "no_db"

        # 10. Merge results
        merged = self.result_merger.merge(
            master_results=all_results,
            crosscut_result=None,
            block_on_severity=config.block_on_severity,
            min_confidence=config.min_confidence,
            ignore_paths=config.ignore_paths,
            diff_files=diffs,
        )

        logger.info(
            "[%s] Review merged: %d findings, event=%s",
            review_id, merged.stats.total_findings, merged.overall_event,
        )

        # 11. Export findings as markdown (for feeding into Claude sessions)
        from pr_review.orchestrator.markdown_export import export_review_markdown
        md_path = self.settings.storage_root / "reviews" / repo_name / f"pr-{pr_number}.md"
        export_review_markdown(merged, repo_name, pr_number, md_path)
        logger.info("[%s] Findings exported to %s", review_id, md_path)

        # 12. Post review
        review_url = await self.review_poster.post_review(repo_name, pr_number, merged)

        # 13. Send medium/low findings to tech debt tracker (fire-and-forget)
        if self._tech_debt_client and merged.findings:
            try:
                await self._tech_debt_client.send_findings(
                    repo=repo_name,
                    pr_number=pr_number,
                    pr_author=event.pull_request.user.login,
                    head_sha=event.head_sha,
                    review_id=review_id,
                    findings=merged.findings,
                )
            except Exception as e:
                logger.warning("[%s] Tech debt tracker unreachable: %s", review_id, e)

        # 14. Cleanup
        self._cleanup(tmp_dir)

        logger.info("[%s] Review posted: %s", review_id, review_url)
        return review_url

    def _cleanup(self, tmp_dir: Path) -> None:
        """Remove temporary files."""
        import shutil
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
