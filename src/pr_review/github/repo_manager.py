"""Clone repos, checkout PR branches, and fetch diffs."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


class RepoManager:
    """Manage local git clones and PR diffs."""

    def __init__(self, storage_root: Path, gh_binary: str = "gh"):
        self.repos_dir = storage_root / "repos"
        self.gh = gh_binary

    def _repo_dir(self, repo_full_name: str) -> Path:
        """Local clone path: {storage_root}/repos/{owner}/{repo}."""
        return self.repos_dir / repo_full_name

    async def ensure_clone(self, repo_full_name: str, clone_url: str, branch: str) -> Path:
        """Clone or update a repo and checkout the given branch. Returns working dir."""
        repo_dir = self._repo_dir(repo_full_name)

        if repo_dir.exists():
            logger.info("Updating existing clone: %s", repo_dir)
            await self._run(["git", "fetch", "--all", "--prune"], cwd=repo_dir)
            await self._run(["git", "checkout", branch], cwd=repo_dir)
            await self._run(["git", "pull", "--ff-only", "origin", branch], cwd=repo_dir)
        else:
            logger.info("Cloning %s into %s", clone_url, repo_dir)
            repo_dir.parent.mkdir(parents=True, exist_ok=True)
            await self._run(
                ["git", "clone", "--depth=1", "-b", branch, clone_url, str(repo_dir)]
            )

        return repo_dir

    async def get_pr_diff(self, repo_full_name: str, pr_number: int) -> str:
        """Fetch the unified diff for a PR using gh CLI."""
        proc = await asyncio.create_subprocess_exec(
            self.gh, "pr", "diff", str(pr_number),
            "--repo", repo_full_name,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(
                f"gh pr diff failed (exit {proc.returncode}): {stderr.decode().strip()}"
            )
        return stdout.decode()

    async def get_pr_files(self, repo_full_name: str, pr_number: int) -> list[str]:
        """Get list of changed file paths in a PR."""
        proc = await asyncio.create_subprocess_exec(
            self.gh, "pr", "view", str(pr_number),
            "--repo", repo_full_name,
            "--json", "files",
            "--jq", ".files[].path",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(
                f"gh pr view failed (exit {proc.returncode}): {stderr.decode().strip()}"
            )
        return [line for line in stdout.decode().splitlines() if line.strip()]

    def cleanup_workdir(self, repo_full_name: str) -> None:
        """Remove local clone for a repo."""
        import shutil
        repo_dir = self._repo_dir(repo_full_name)
        if repo_dir.exists():
            shutil.rmtree(repo_dir)

    async def _run(self, cmd: list[str], cwd: Path | None = None) -> str:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(
                f"Command failed: {' '.join(cmd)}\n{stderr.decode().strip()}"
            )
        return stdout.decode()
