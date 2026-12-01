"""CLI for testing the review pipeline locally against a real PR."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import sys
from pathlib import Path

from pr_review.config import AppSettings
from pr_review.github.config_loader import load_review_config
from pr_review.github.repo_manager import RepoManager
from pr_review.github.review_poster import ReviewPoster
from pr_review.indexing.db_manager import DBManager
from pr_review.indexing.mcp_config import generate_mcp_config, write_mcp_config
from pr_review.models import MergedReview
from pr_review.orchestrator.crosscut_runner import CrossCutRunner
from pr_review.orchestrator.diff_parser import parse_diff
from pr_review.orchestrator.language_detect import detect_masters
from pr_review.orchestrator.master_runner import MasterRunner
from pr_review.orchestrator.result_merger import ResultMerger
from pr_review.orchestrator.retry import IndexStrategy
from pr_review.static_tools.runner import run_all_static_tools

logger = logging.getLogger(__name__)


def parse_pr_url(url: str) -> tuple[str, int]:
    """Parse a GitHub PR URL into (repo_full_name, pr_number).

    Accepts:
        https://github.com/owner/repo/pull/123
        owner/repo#123
        owner/repo 123
    """
    # Full URL
    m = re.match(r"https?://github\.com/([^/]+/[^/]+)/pull/(\d+)", url)
    if m:
        return m.group(1), int(m.group(2))

    # owner/repo#123
    m = re.match(r"([^/]+/[^#\s]+)#(\d+)", url)
    if m:
        return m.group(1), int(m.group(2))

    # owner/repo 123
    parts = url.strip().split()
    if len(parts) == 2 and "/" in parts[0] and parts[1].isdigit():
        return parts[0], int(parts[1])

    raise ValueError(f"Cannot parse PR reference: {url!r}\n"
                     "Expected: https://github.com/owner/repo/pull/123 or owner/repo#123")


async def run_local_review(
    repo_full_name: str,
    pr_number: int,
    dry_run: bool = True,
    skip_masters: bool = False,
    skip_crosscut: bool = False,
    skip_static: bool = False,
    model: str | None = None,
    max_budget: float | None = None,
    srclight_db: str | None = None,
    verbose: bool = False,
    crosscut_sequential: bool = False,
    crosscut_stagger_seconds: float = 0.0,
) -> MergedReview:
    """Run the review pipeline locally against a real PR.

    Args:
        dry_run: If True, print the review but don't post it to GitHub.
        skip_masters: Skip Language Masters (useful for testing crosscut only).
        skip_crosscut: Skip cross-cutting agents.
        skip_static: Skip static analysis tools.
        model: Override the model (default: sonnet).
        max_budget: Override the total budget.
        srclight_db: Path to a srclight index.db to use (skips GPU worker).
    """
    settings = AppSettings()
    storage_root = settings.storage_root
    storage_root.mkdir(parents=True, exist_ok=True)

    repo_manager = RepoManager(storage_root, settings.gh_binary)
    review_poster = ReviewPoster(settings.gh_binary)
    result_merger = ResultMerger(review_poster)
    master_runner = MasterRunner(settings)
    crosscut_runner = CrossCutRunner(settings)

    # 1. Fetch the diff
    print(f"\n--- Fetching diff for {repo_full_name}#{pr_number} ---")
    diff_text = await repo_manager.get_pr_diff(repo_full_name, pr_number)
    diffs = parse_diff(diff_text)

    if not diffs:
        print("Empty diff — nothing to review.")
        sys.exit(0)

    print(f"Parsed {len(diffs)} file(s) in diff")
    for d in diffs:
        print(f"  {d.status:10s} {d.new_path} ({d.language or 'unknown'})")

    # 2. Clone repo
    clone_url = f"https://github.com/{repo_full_name}.git"

    # Get the PR's head branch
    import subprocess
    result = subprocess.run(
        [settings.gh_binary, "pr", "view", str(pr_number),
         "--repo", repo_full_name, "--json", "headRefName", "--jq", ".headRefName"],
        capture_output=True, text=True,
    )
    head_branch = result.stdout.strip() or "main"

    print(f"\n--- Cloning {repo_full_name} (branch: {head_branch}) ---")
    repo_path = await repo_manager.ensure_clone(repo_full_name, clone_url, head_branch)
    print(f"Repo at: {repo_path}")

    # 3. Load config
    config = await load_review_config(repo_path)
    if model:
        config.model = model
    if max_budget is not None:
        config.max_budget_per_review = max_budget
    budget_str = f"${config.max_budget_per_review:.2f}" if config.max_budget_per_review else "unlimited"
    print(f"\nConfig: model={config.model}, budget={budget_str}, "
          f"block_on={config.block_on_severity}")

    # 4. MCP config
    mcp_config_path = None
    strategy = IndexStrategy.NO_DB

    if srclight_db:
        db_path = Path(srclight_db)
        if db_path.exists():
            mcp_config = generate_mcp_config(srclight_db_path=db_path)
            tmp_dir = storage_root / "tmp" / "local-test"
            mcp_config_path = write_mcp_config(mcp_config, output_dir=tmp_dir)
            strategy = IndexStrategy.FRESH_DB
            print(f"\nUsing srclight DB: {db_path}")
        else:
            print(f"\nWARNING: srclight DB not found: {db_path}")
    else:
        print("\nNo srclight DB provided — running in degraded mode (grep/Read/Glob only)")
        print("  Tip: pass --srclight-db /path/to/.srclight/index.db for better reviews")

    # 5. Detect languages
    assignments = detect_masters(diffs)
    print(f"\n--- Language Masters: {[a.master_name for a in assignments]} ---")

    # 6. Static tools
    static_results: dict[str, str] = {}
    if not skip_static:
        print("\n--- Running static analysis ---")
        changed_files = [d.new_path for d in diffs if d.status != "deleted"]
        try:
            static_results = await run_all_static_tools(repo_path, changed_files)
            for tool, output in static_results.items():
                status = "OK" if not output.startswith("Error") else "FAILED"
                print(f"  {tool}: {status}")
                if not output.startswith("Error") and output != f"No {tool} findings.":
                    print(f"    {output[:200]}")
        except Exception as e:
            print(f"  Static tools failed: {e}")
    else:
        print("\n--- Skipping static analysis ---")

    # 7. Budget split
    total_budget = config.max_budget_per_review
    master_budget = total_budget * 0.6
    crosscut_budget = total_budget * 0.4

    # 8. Language Masters
    master_results = []
    if not skip_masters and assignments:
        print(f"\n--- Running {len(assignments)} Language Master(s) "
              f"(budget=${master_budget:.2f} total) ---")
        master_results = await master_runner.run_all_masters(
            assignments=assignments,
            repo_path=repo_path,
            mcp_config_path=mcp_config_path,
            model=config.model,
            total_budget=master_budget,
            verbose=verbose,
        )
        for r in master_results:
            print(f"  {r.agent_name}: {len(r.findings)} finding(s), "
                  f"${r.raw_cost_usd or 0:.3f}, {r.duration_seconds or 0:.0f}s")
    else:
        print("\n--- Skipping Language Masters ---")

    # 9. Cross-cutting agents (each as separate subprocess, in parallel)
    crosscut_results = []
    if not skip_crosscut:
        budget_str = f"budget=${crosscut_budget:.2f}" if crosscut_budget else "unlimited"
        print(f"\n--- Running cross-cutting agents ({budget_str}) ---")
        crosscut_results = await crosscut_runner.run_agents(
            repo_path=repo_path,
            diffs=diffs,
            mcp_config_path=mcp_config_path,
            enabled_agents=config.agents,
            static_results=static_results,
            model=config.model,
            max_budget=crosscut_budget,
            verbose=verbose,
            sequential=crosscut_sequential,
            stagger_seconds=crosscut_stagger_seconds,
        )
        for r in crosscut_results:
            print(f"  {r.agent_name}: {len(r.findings)} finding(s), "
                  f"${r.raw_cost_usd or 0:.3f}, {r.duration_seconds or 0:.0f}s")
    else:
        print("\n--- Skipping cross-cutting agents ---")

    # 10. Merge
    print("\n--- Merging results ---")
    all_results = master_results + crosscut_results
    merged = result_merger.merge(
        master_results=all_results,
        crosscut_result=None,
        block_on_severity=config.block_on_severity,
        min_confidence=config.min_confidence,
        ignore_paths=config.ignore_paths,
        diff_files=diffs,
    )

    # 11. Display results
    print(f"\n{'='*60}")
    print(f"REVIEW RESULT: {merged.overall_event}")
    print(f"{'='*60}")
    print(f"\nFindings: {merged.stats.total_findings}")
    print(f"Severity breakdown: {merged.stats.by_severity}")
    print(f"Inline comments: {len(merged.inline_comments)}")
    print(f"Total cost: ${merged.stats.total_cost_usd:.3f}")
    print(f"Total duration: {merged.stats.total_duration_seconds:.0f}s")

    if merged.findings:
        print(f"\n--- Findings ---")
        for f in merged.findings:
            location = f"{f.file}:{f.line}" if f.line else f.file
            print(f"\n[{f.severity.value.upper()}] [{f.confidence.value}] {f.title}")
            print(f"  Location: {location}")
            print(f"  Agent: {f.source_agent}")
            print(f"  {f.body[:300]}")
            if f.suggestion:
                print(f"  Suggestion: {f.suggestion[:200]}")

    print(f"\n--- Summary ---")
    print(merged.summary_body)

    if merged.inline_comments:
        print(f"\n--- Inline Comments ({len(merged.inline_comments)}) ---")
        for c in merged.inline_comments:
            print(f"\n  {c.path}:{c.line}")
            print(f"  {c.body[:200]}")

    # 12. Save results
    save_path = storage_root / "last-review.json"
    save_path.write_text(json.dumps({
        "repo": repo_full_name,
        "pr_number": pr_number,
        "review": merged.model_dump(),
    }, indent=2, default=str))
    print(f"\nResults saved to: {save_path}")

    # 13. Export markdown for Claude sessions
    from pr_review.orchestrator.markdown_export import export_review_markdown
    md_path = storage_root / "reviews" / repo_full_name / f"pr-{pr_number}.md"
    export_review_markdown(merged, repo_full_name, pr_number, md_path)
    print(f"Markdown export: {md_path}")

    # 13. Post or dry-run
    if not dry_run:
        print(f"\n--- Posting review to {repo_full_name}#{pr_number} ---")
        review_url = await review_poster.post_review(repo_full_name, pr_number, merged)
        print(f"Review posted: {review_url}")
    else:
        print(f"\n--- DRY RUN: review NOT posted ---")
        print(f"To post this review: pr-review-test {repo_full_name}#{pr_number} --post-saved")

    return merged


async def re_evaluate_pr(
    repo_full_name: str,
    pr_number: int,
    model: str | None = None,
    max_budget: float | None = None,
    srclight_db: str | None = None,
    verbose: bool = False,
    post: bool = False,
) -> None:
    """Re-run review on an updated PR and compare against previous findings."""
    settings = AppSettings()
    storage_root = settings.storage_root
    save_path = storage_root / "last-review.json"

    # Load previous review
    previous_findings: list[dict] = []
    if save_path.exists():
        data = json.loads(save_path.read_text())
        if data.get("repo") == repo_full_name and data.get("pr_number") == pr_number:
            previous_findings = data["review"]["findings"]
            print(f"Loaded previous review: {len(previous_findings)} findings")
        else:
            print(f"Previous review is for {data.get('repo')}#{data.get('pr_number')}, not {repo_full_name}#{pr_number}")
            print("Running fresh review (no comparison).")

    # Run fresh review
    merged = await run_local_review(
        repo_full_name=repo_full_name,
        pr_number=pr_number,
        dry_run=not post,
        model=model,
        max_budget=max_budget,
        srclight_db=srclight_db,
        verbose=verbose,
    )

    if not previous_findings:
        return

    # Compare old vs new
    def _key(f: dict) -> str:
        title = f.get("title", "")[:40].lower()
        return f"{f.get('file', '')}:{title}"

    old_keys = {_key(f): f for f in previous_findings}
    new_keys = {_key(f): f for f in [fi.model_dump() for fi in merged.findings]}

    resolved = [old_keys[k] for k in old_keys if k not in new_keys]
    still_open = [old_keys[k] for k in old_keys if k in new_keys]
    new_items = [new_keys[k] for k in new_keys if k not in old_keys]

    print(f"\n{'='*60}")
    print(f"  RE-EVALUATION COMPARISON")
    print(f"{'='*60}")
    print(f"\n  Previous: {len(previous_findings)} findings")
    print(f"  Current:  {len(merged.findings)} findings")
    print(f"  Resolved: {len(resolved)}")
    print(f"  Still open: {len(still_open)}")
    print(f"  New:      {len(new_items)}")

    if resolved:
        print(f"\n  --- RESOLVED (no longer flagged) ---")
        for f in resolved:
            sev = f.get("severity", "?").upper()
            print(f"  [{sev}] {f.get('file', '?')}: {f.get('title', '?')[:60]}")

    if new_items:
        print(f"\n  --- NEW (introduced since last review) ---")
        for f in new_items:
            sev = f.get("severity", "?").upper()
            print(f"  [{sev}] {f.get('file', '?')}: {f.get('title', '?')[:60]}")

    if still_open:
        print(f"\n  --- STILL OPEN ---")
        for f in still_open:
            sev = f.get("severity", "?").upper()
            print(f"  [{sev}] {f.get('file', '?')}: {f.get('title', '?')[:60]}")

    # Update tech debt tracker if configured
    if settings.tech_debt_tracker_url and resolved:
        print(f"\n  Notifying tech debt tracker of {len(resolved)} resolved items...")
        try:
            import httpx
            async with httpx.AsyncClient(timeout=30) as client:
                for f in resolved:
                    # Find matching items in the tracker and resolve them
                    # This is a best-effort update
                    pass
            print("  (Tech debt tracker integration for re-evaluate coming soon)")
        except Exception as e:
            print(f"  Tech debt tracker notification failed: {e}")


async def post_saved_review(pr_ref: str) -> None:
    """Post a previously saved review result."""
    settings = AppSettings()
    save_path = settings.storage_root / "last-review.json"

    if not save_path.exists():
        print(f"No saved review found at {save_path}")
        print("Run a review first (without --post), then use --post-saved.")
        sys.exit(1)

    data = json.loads(save_path.read_text())
    saved_repo = data["repo"]
    saved_pr = data["pr_number"]

    # Parse the PR ref to verify it matches
    repo, pr_number = parse_pr_url(pr_ref)
    if repo != saved_repo or pr_number != saved_pr:
        print(f"Saved review is for {saved_repo}#{saved_pr}, but you asked for {repo}#{pr_number}")
        print("Run a new review or use the correct PR reference.")
        sys.exit(1)

    merged = MergedReview(**data["review"])
    print(f"Loaded saved review: {merged.stats.total_findings} findings, event={merged.overall_event}")

    poster = ReviewPoster(settings.gh_binary)
    print(f"\n--- Posting review to {repo}#{pr_number} ---")
    review_url = await poster.post_review(repo, pr_number, merged)
    print(f"Review posted: {review_url}")


def main():
    parser = argparse.ArgumentParser(
        description="Test PR review locally against a real GitHub PR.",
        epilog="Examples:\n"
               "  pr-review-test owner/repo#123\n"
               "  pr-review-test https://github.com/owner/repo/pull/123\n"
               "  pr-review-test owner/repo#123 --post\n"
               "  pr-review-test owner/repo#123 --skip-masters --model opus",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("pr", help="PR reference: URL, owner/repo#123, or 'owner/repo 123'")
    parser.add_argument("--post", action="store_true",
                        help="Actually post the review to GitHub (default: dry-run)")
    parser.add_argument("--post-saved", action="store_true",
                        help="Post the last saved dry-run review (skip re-running)")
    parser.add_argument("--re-evaluate", action="store_true",
                        help="Re-run review and compare against previous findings (shows resolved/new/open)")
    parser.add_argument("--skip-masters", action="store_true",
                        help="Skip Language Masters")
    parser.add_argument("--skip-crosscut", action="store_true",
                        help="Skip cross-cutting agents")
    parser.add_argument("--skip-static", action="store_true",
                        help="Skip static analysis tools")
    parser.add_argument("--model", default=None,
                        help="Override Claude model (e.g., sonnet, opus)")
    parser.add_argument("--max-budget", type=float, default=None,
                        help="Override max budget in USD")
    parser.add_argument("--srclight-db", default=None,
                        help="Path to srclight index.db for deep code analysis")
    parser.add_argument("--crosscut-sequential", action="store_true",
                        help="Run cross-cutting agents one at a time (avoids API rate limits)")
    parser.add_argument("--crosscut-stagger", type=float, default=0.0, metavar="SECONDS",
                        help="Delay between cross-cutting agent launches")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="Verbose logging")

    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )

    if args.post_saved:
        asyncio.run(post_saved_review(args.pr))
    elif args.re_evaluate:
        repo, pr_number = parse_pr_url(args.pr)
        asyncio.run(re_evaluate_pr(
            repo_full_name=repo,
            pr_number=pr_number,
            model=args.model,
            max_budget=args.max_budget,
            srclight_db=args.srclight_db,
            verbose=args.verbose,
            post=args.post,
        ))
    else:
        repo, pr_number = parse_pr_url(args.pr)
        asyncio.run(run_local_review(
            repo_full_name=repo,
            pr_number=pr_number,
            dry_run=not args.post,
            skip_masters=args.skip_masters,
            skip_crosscut=args.skip_crosscut,
            skip_static=args.skip_static,
            model=args.model,
            max_budget=args.max_budget,
            srclight_db=args.srclight_db,
            verbose=args.verbose,
            crosscut_sequential=args.crosscut_sequential,
            crosscut_stagger_seconds=args.crosscut_stagger,
        ))


if __name__ == "__main__":
    main()
