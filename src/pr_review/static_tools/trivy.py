"""Trivy vulnerability scanning wrapper."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


async def run_trivy(repo_path: Path) -> str:
    """Run trivy filesystem scan for dependency vulnerabilities."""
    cmd = [
        "trivy", "fs",
        "--format", "json",
        "--scanners", "vuln",
        "--quiet",
        str(repo_path),
    ]

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()

    if proc.returncode != 0:
        logger.warning("trivy error (exit %d): %s", proc.returncode, stderr.decode()[:300])
        return f"trivy error: {stderr.decode()[:300]}"

    try:
        data = json.loads(stdout.decode())
        results = data.get("Results", [])
        all_vulns = []
        for result in results:
            target = result.get("Target", "?")
            for vuln in result.get("Vulnerabilities", []):
                all_vulns.append({
                    "target": target,
                    "id": vuln.get("VulnerabilityID", "?"),
                    "pkg": vuln.get("PkgName", "?"),
                    "version": vuln.get("InstalledVersion", "?"),
                    "fixed": vuln.get("FixedVersion", ""),
                    "severity": vuln.get("Severity", "?"),
                    "title": vuln.get("Title", ""),
                })

        if not all_vulns:
            return "No dependency vulnerabilities found."

        lines = [f"Found {len(all_vulns)} vulnerability(ies):\n"]
        for v in all_vulns[:30]:
            fixed = f" (fix: {v['fixed']})" if v["fixed"] else ""
            lines.append(
                f"- [{v['severity']}] {v['id']}: {v['pkg']}@{v['version']}{fixed} — {v['title'][:150]}"
            )

        return "\n".join(lines)
    except json.JSONDecodeError:
        return f"trivy output parse error: {stdout.decode()[:300]}"
