"""Spawn Claude Code subprocess per Language Master, collect structured findings."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path

from pr_review.config import AppSettings
from pr_review.masters.base_prompt import (
    FALLBACK_ALLOWED_TOOLS,
    MASTER_ALLOWED_TOOLS,
    build_master_prompt,
)
from pr_review.models import Confidence, Finding, ReviewResult, Severity
from pr_review.orchestrator.diff_parser import format_hunks_for_prompt
from pr_review.orchestrator.language_detect import MasterAssignment

logger = logging.getLogger(__name__)


def _get(d: dict, *keys, default=None):
    """Get first matching key from dict, or default."""
    for k in keys:
        if k in d:
            return d[k]
    return default


def _get_required(d: dict, *keys) -> str:
    """Get first matching key from dict, or raise KeyError."""
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    raise KeyError(keys[0])


class MasterRunner:
    """Spawn parallel Claude Code subprocesses for Language Masters."""

    def __init__(self, settings: AppSettings):
        self.settings = settings

    async def run_master(
        self,
        assignment: MasterAssignment,
        repo_path: Path,
        mcp_config_path: Path | None,
        model: str = "sonnet",
        max_budget: float = 0.30,
        verbose: bool = False,
    ) -> ReviewResult:
        """Run a single Language Master as a Claude Code subprocess."""
        master_name = assignment.master_name
        has_srclight = mcp_config_path is not None

        # Build the prompt
        diff_content = format_hunks_for_prompt(assignment.files)
        prompt = build_master_prompt(
            master_name=master_name,
            diff_content=diff_content,
            has_srclight=has_srclight,
        )

        # Build command — no prompt arg, we'll pipe it via stdin
        allowed_tools = MASTER_ALLOWED_TOOLS if has_srclight else FALLBACK_ALLOWED_TOOLS
        cmd = [
            self.settings.claude_binary,
            "--print",
            "--output-format", "json",
            "--model", model,
            "--allowedTools", ",".join(allowed_tools),
            "--dangerously-skip-permissions",
            "--no-session-persistence",
        ]

        if max_budget and max_budget > 0:
            cmd.extend(["--max-budget-usd", str(max_budget)])

        if mcp_config_path:
            cmd.extend(["--mcp-config", str(mcp_config_path)])

        if verbose:
            cmd.append("--verbose")

        budget_str = f"budget=${max_budget:.2f}" if max_budget else "no budget cap"
        logger.info("Starting %s master (%s)", master_name, budget_str)
        start = time.monotonic()

        # Pipe prompt via stdin to avoid "Argument list too long"
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(repo_path),
        )
        stdout, stderr = await proc.communicate(input=prompt.encode("utf-8"))
        duration = time.monotonic() - start

        logger.info(
            "%s master completed in %.1fs (exit=%d)",
            master_name, duration, proc.returncode,
        )

        if verbose:
            # Save raw JSON stdout for inspection (contains all tool call events)
            raw_path = repo_path / f".pr-review-{master_name}-raw.json"
            raw_path.write_bytes(stdout)
            logger.info("%s master raw output saved: %s (%d bytes)", master_name, raw_path, len(stdout))

        if proc.returncode != 0:
            logger.error(
                "%s master failed: %s", master_name, stderr.decode()[:500]
            )
            return ReviewResult(
                agent_name=f"{master_name}_master",
                findings=[],
                duration_seconds=duration,
            )

        # Parse output
        return self._parse_output(stdout.decode(), master_name, duration)

    def _find_result_event(self, raw: str) -> dict:
        """Extract the result event from Claude Code's JSON output.

        Claude Code --output-format json produces either:
        1. A JSON array of events (init, messages, result)
        2. Newline-delimited JSON objects
        3. A single JSON object (the result)

        We need the event with type=result.
        """
        parsed = json.loads(raw)

        # Case 1: Array of events — find the result event
        if isinstance(parsed, list):
            for event in reversed(parsed):  # result is typically last
                if isinstance(event, dict) and event.get("type") == "result":
                    return event
            # No result event found — maybe the last item IS the result
            if parsed and isinstance(parsed[-1], dict):
                return parsed[-1]
            return {}

        # Case 2: Single dict — might be the result directly
        if isinstance(parsed, dict):
            return parsed

        return {}

    def _parse_output(self, raw: str, master_name: str, duration: float) -> ReviewResult:
        """Parse Claude Code JSON output into ReviewResult."""
        try:
            output = self._find_result_event(raw)

            cost = output.get("total_cost_usd", output.get("cost_usd", 0.0))
            num_turns = output.get("num_turns", 0)
            result_str = output.get("result", "")

            logger.info(
                "%s master: $%.3f, %d turns, stop=%s",
                master_name, cost, num_turns, output.get("stop_reason", "?"),
            )

            structured = self._extract_structured(result_str)
            if structured:
                findings = self._parse_findings(structured, master_name)
            else:
                logger.warning("%s master returned no parseable JSON in result", master_name)
                findings = []

            return ReviewResult(
                agent_name=f"{master_name}_master",
                findings=findings,
                raw_cost_usd=cost,
                duration_seconds=duration,
            )
        except (json.JSONDecodeError, TypeError) as e:
            logger.error(
                "%s master output parse error: %s\nRaw: %s",
                master_name, e, raw[:500],
            )
            return ReviewResult(
                agent_name=f"{master_name}_master",
                findings=[],
                duration_seconds=duration,
            )

    def _extract_structured(self, result_str: str | dict) -> dict | None:
        """Extract the findings JSON from the result field."""
        if isinstance(result_str, dict):
            return result_str

        if not isinstance(result_str, str) or not result_str.strip():
            return None

        # Direct JSON parse
        try:
            parsed = json.loads(result_str)
            if isinstance(parsed, dict):
                return parsed
            # Claude sometimes returns the findings array directly
            if isinstance(parsed, list):
                return {"findings": parsed}
        except json.JSONDecodeError:
            pass

        # Extract from ```json ... ``` blocks
        m = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", result_str)
        if m:
            try:
                return json.loads(m.group(1))
            except json.JSONDecodeError:
                pass

        # Find bare {"findings": [...]} in text
        m = re.search(r'(\{"findings"\s*:\s*\[[\s\S]*\]\s*\})', result_str)
        if m:
            try:
                return json.loads(m.group(1))
            except json.JSONDecodeError:
                pass

        return None

    def _parse_findings(self, structured: dict, master_name: str) -> list[Finding]:
        """Parse the structured JSON output into Finding objects."""
        findings = []
        raw_list = structured.get("findings", [])

        # Log first item to see actual structure
        if raw_list:
            first = raw_list[0]
            if isinstance(first, dict):
                logger.info("%s finding keys: %s", master_name, list(first.keys()))
                logger.info("%s first finding sample: %s", master_name, json.dumps(first, default=str)[:500])
            else:
                logger.info("%s first finding is %s: %s", master_name, type(first).__name__, str(first)[:500])

        for raw in raw_list:
            if not isinstance(raw, dict):
                logger.warning("Skipping non-dict finding from %s: %s", master_name, type(raw).__name__)
                continue
            try:
                finding = Finding(
                    id=_get(raw, "id", "UNKNOWN"),
                    source_agent=f"{master_name}_master",
                    severity=Severity(_get_required(raw, "severity", "level", "sev")),
                    confidence=Confidence(_get_required(raw, "confidence", "conf")),
                    file=_get_required(raw, "file", "path", "filename", "file_path"),
                    line=_get(raw, "line", "start_line", "line_number"),
                    end_line=_get(raw, "end_line", "endLine", "end_line_number"),
                    title=_get_required(raw, "title", "summary", "name", "message"),
                    body=_get_required(raw, "body", "description", "detail", "details", "explanation"),
                    suggestion=_get(raw, "suggestion", "fix", "recommended_fix", "suggested_fix"),
                )
                findings.append(finding)
            except (KeyError, ValueError) as e:
                logger.warning(
                    "Skipping malformed finding from %s: %s (keys: %s)",
                    master_name, e, list(raw.keys()),
                )
        return findings

    async def run_all_masters(
        self,
        assignments: list[MasterAssignment],
        repo_path: Path,
        mcp_config_path: Path | None,
        model: str = "sonnet",
        total_budget: float = 1.00,
        verbose: bool = False,
    ) -> list[ReviewResult]:
        """Run all Language Masters in parallel, return collected results."""
        if not assignments:
            return []

        budget_per_master = total_budget / len(assignments) if total_budget else 0
        budget_str = f"budget=${budget_per_master:.2f} each" if budget_per_master else "no budget cap"
        logger.info(
            "Spawning %d masters: %s (%s)",
            len(assignments),
            [a.master_name for a in assignments],
            budget_str,
        )

        tasks = [
            self.run_master(
                assignment=a,
                repo_path=repo_path,
                mcp_config_path=mcp_config_path,
                model=model,
                max_budget=budget_per_master,
                verbose=verbose,
            )
            for a in assignments
        ]

        results = await asyncio.gather(*tasks, return_exceptions=True)

        final: list[ReviewResult] = []
        for i, result in enumerate(results):
            if isinstance(result, Exception):
                logger.error(
                    "%s master raised exception: %s",
                    assignments[i].master_name, result,
                )
                final.append(ReviewResult(
                    agent_name=f"{assignments[i].master_name}_master",
                    findings=[],
                ))
            else:
                final.append(result)

        return final
