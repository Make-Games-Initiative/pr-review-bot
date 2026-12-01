"""Semgrep static analysis wrapper."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


async def run_semgrep(
    repo_path: Path,
    changed_files: list[str] | None = None,
) -> str:
    """Run semgrep with auto config and return a text summary of findings."""
    cmd = [
        "semgrep", "scan",
        "--config", "auto",
        "--json",
        "--quiet",
    ]

    if changed_files:
        cmd.extend(changed_files)
    else:
        cmd.append(str(repo_path))

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(repo_path),
    )
    stdout, stderr = await proc.communicate()

    # semgrep returns exit code 1 when findings exist, which is expected
    if proc.returncode not in (0, 1):
        logger.warning("semgrep error (exit %d): %s", proc.returncode, stderr.decode()[:300])
        return f"semgrep error: {stderr.decode()[:300]}"

    try:
        data = json.loads(stdout.decode())
        results = data.get("results", [])
        if not results:
            return "No semgrep findings."

        lines = [f"Found {len(results)} semgrep finding(s):\n"]
        for r in results[:50]:  # Cap at 50 to avoid prompt bloat
            path = r.get("path", "?")
            line = r.get("start", {}).get("line", "?")
            rule = r.get("check_id", "unknown")
            severity = r.get("extra", {}).get("severity", "unknown")
            message = r.get("extra", {}).get("message", "")
            lines.append(f"- [{severity}] {path}:{line} — {rule}: {message[:200]}")

        return "\n".join(lines)
    except json.JSONDecodeError:
        return f"semgrep output parse error: {stdout.decode()[:300]}"
