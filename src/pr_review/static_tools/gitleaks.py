"""Gitleaks secret detection wrapper."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


async def run_gitleaks(repo_path: Path) -> str:
    """Run gitleaks to detect secrets in the repository."""
    cmd = [
        "gitleaks", "detect",
        "--source", str(repo_path),
        "--report-format", "json",
        "--report-path", "/dev/stdout",
        "--no-git",  # Scan files, not git history
    ]

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()

    # gitleaks returns exit code 1 when leaks found
    if proc.returncode not in (0, 1):
        logger.warning("gitleaks error (exit %d): %s", proc.returncode, stderr.decode()[:300])
        return f"gitleaks error: {stderr.decode()[:300]}"

    try:
        findings = json.loads(stdout.decode()) if stdout.strip() else []
        if not findings:
            return "No secrets detected."

        lines = [f"ALERT: {len(findings)} potential secret(s) detected:\n"]
        for f in findings[:20]:
            path = f.get("File", "?")
            line = f.get("StartLine", "?")
            rule = f.get("RuleID", "unknown")
            match = f.get("Match", "")[:50]
            lines.append(f"- {path}:{line} — {rule}: {match}...")

        return "\n".join(lines)
    except json.JSONDecodeError:
        if proc.returncode == 0:
            return "No secrets detected."
        return f"gitleaks output parse error: {stdout.decode()[:300]}"
