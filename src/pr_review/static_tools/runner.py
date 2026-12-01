"""Run static analysis tools in parallel."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from pr_review.static_tools.gitleaks import run_gitleaks
from pr_review.static_tools.semgrep import run_semgrep
from pr_review.static_tools.trivy import run_trivy

logger = logging.getLogger(__name__)


async def run_all_static_tools(
    repo_path: Path,
    changed_files: list[str] | None = None,
) -> dict[str, str]:
    """Run all static analysis tools in parallel.

    Returns a dict of {tool_name: output_text} for inclusion in the agent prompt.
    """
    results = await asyncio.gather(
        run_semgrep(repo_path, changed_files),
        run_gitleaks(repo_path),
        run_trivy(repo_path),
        return_exceptions=True,
    )

    tools = ["semgrep", "gitleaks", "trivy"]
    output = {}
    for name, result in zip(tools, results):
        if isinstance(result, Exception):
            logger.warning("%s failed: %s", name, result)
            output[name] = f"Error: {result}"
        else:
            output[name] = result

    return output
