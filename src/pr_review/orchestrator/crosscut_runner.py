"""Run each cross-cutting agent as its own Claude Code subprocess, in parallel."""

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
    build_output_schema_block,
)
from pr_review.models import Confidence, Finding, ReviewResult, Severity
from pr_review.orchestrator.diff_parser import FileDiff, format_hunks_for_prompt

logger = logging.getLogger(__name__)

AGENTS_DIR = Path(__file__).parent.parent / "agents"

# Kept in sync with the srclight MCP server's tool surface. Admin/maintenance
# tools (reindex, restart_server, setup_guide, embedding_health,
# embedding_status, server_stats) are deliberately excluded — cross-cutting
# agents shouldn't be able to mutate or restart the index server.
CROSSCUT_ALLOWED_TOOLS = [
    # Orientation
    "mcp__srclight__codebase_map",
    "mcp__srclight__list_projects",
    "mcp__srclight__index_status",
    # Search
    "mcp__srclight__hybrid_search",
    "mcp__srclight__semantic_search",
    "mcp__srclight__search_symbols",
    # Read / inspect
    "mcp__srclight__get_symbol",
    "mcp__srclight__get_signature",
    "mcp__srclight__symbols_in_file",
    # Graph navigation
    "mcp__srclight__get_callers",
    "mcp__srclight__get_callees",
    "mcp__srclight__get_dependents",
    "mcp__srclight__get_implementors",
    "mcp__srclight__get_type_hierarchy",
    "mcp__srclight__get_tests_for",
    # Build / platform awareness
    "mcp__srclight__get_build_targets",
    "mcp__srclight__get_platform_variants",
    "mcp__srclight__platform_conditionals",
    # Git / change awareness
    "mcp__srclight__blame_symbol",
    "mcp__srclight__recent_changes",
    "mcp__srclight__whats_changed",
    "mcp__srclight__changes_to",
    "mcp__srclight__git_hotspots",
    # Context7 for library docs
    "mcp__context7__resolve-library-id",
    "mcp__context7__query-docs",
    # Fallback file access
    "Read",
    "Grep",
    "Glob",
]

PREFIX_MAP = {
    "security": ("SEC", "security_agent"),
    "testing": ("TEST", "testing_agent"),
    "blast_radius": ("BLAST", "blast_radius_agent"),
    "code_quality": ("QUAL", "code_quality_agent"),
    "dependencies": ("DEP", "dependencies_agent"),
}


def _get(d: dict, *keys, default=None):
    for k in keys:
        if k in d:
            return d[k]
    return default


def _get_required(d: dict, *keys) -> str:
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    raise KeyError(keys[0])


def _load_agent_prompt(agent_name: str) -> str:
    prompt_file = AGENTS_DIR / f"{agent_name}.md"
    if prompt_file.exists():
        return prompt_file.read_text()
    return ""


def _build_agent_prompt(
    agent_name: str,
    diffs: list[FileDiff],
    static_results: dict[str, str],
    has_srclight: bool = True,
) -> str:
    """Build the prompt for a single cross-cutting agent."""
    prefix, _ = PREFIX_MAP.get(agent_name, ("UNK", "unknown_agent"))
    agent_prompt = _load_agent_prompt(agent_name)

    parts = []
    parts.append(f"You are the **{agent_name.replace('_', ' ').title()} Agent** — a specialized code reviewer.\n")

    if not has_srclight:
        parts.append("**WARNING**: srclight is NOT available. Use Read, Grep, Glob for codebase exploration.\n")

    # Mandatory tool usage
    parts.append("## MANDATORY Tool Usage")
    parts.append("You MUST use srclight tools before producing findings. Do NOT skip to answering.")
    parts.append("Use ToolSearch to load tools first (e.g., `ToolSearch(\"select:mcp__srclight__codebase_map\")`).")
    parts.append("1. Call `mcp__srclight__codebase_map()` to orient yourself.")
    parts.append("2. Use srclight tools relevant to your agent role (see below).")
    parts.append("3. Use context7 when checking library API usage.")
    parts.append("")

    # Static tool results (only include relevant ones)
    relevant_static = {
        "security": ["semgrep", "gitleaks"],
        "dependencies": ["trivy"],
    }
    tools_for_agent = relevant_static.get(agent_name, [])
    for tool_name in tools_for_agent:
        output = static_results.get(tool_name, "")
        if output and not output.startswith("Error:"):
            parts.append(f"## {tool_name} Results\n```\n{output[:3000]}\n```\n")

    # Agent-specific instructions
    if agent_prompt:
        parts.append(f"## Your Review Focus\n\n{agent_prompt}\n")

    # Diff
    diff_text = format_hunks_for_prompt(diffs)
    parts.append(f"## PR Diff\n\n{diff_text}\n")

    # Canonical output schema — same block as the Language Masters use, so
    # the parser's strict field-name expectations hold everywhere.
    parts.append(build_output_schema_block(prefix))

    return "\n".join(parts)


class CrossCutRunner:
    """Run each cross-cutting agent as its own Claude Code subprocess, in parallel."""

    def __init__(self, settings: AppSettings):
        self.settings = settings

    async def run_agent(
        self,
        agent_name: str,
        repo_path: Path,
        diffs: list[FileDiff],
        mcp_config_path: Path | None,
        static_results: dict[str, str],
        model: str = "sonnet",
        max_budget: float = 0.50,
        verbose: bool = False,
    ) -> ReviewResult:
        """Run a single cross-cutting agent as a Claude Code subprocess."""
        has_srclight = mcp_config_path is not None
        _, source_agent = PREFIX_MAP.get(agent_name, ("UNK", "unknown_agent"))

        prompt = _build_agent_prompt(
            agent_name=agent_name,
            diffs=diffs,
            static_results=static_results,
            has_srclight=has_srclight,
        )

        allowed_tools = CROSSCUT_ALLOWED_TOOLS if has_srclight else FALLBACK_ALLOWED_TOOLS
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
        logger.info("Starting %s agent (%s)", agent_name, budget_str)
        start = time.monotonic()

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
            "%s agent completed in %.1fs (exit=%d)",
            agent_name, duration, proc.returncode,
        )

        if verbose:
            raw_path = repo_path / f".pr-review-{agent_name}-raw.json"
            raw_path.write_bytes(stdout)
            logger.info("%s agent raw output saved: %s (%d bytes)", agent_name, raw_path, len(stdout))

        if proc.returncode != 0:
            logger.error("%s agent failed: %s", agent_name, stderr.decode()[:500])
            return ReviewResult(agent_name=source_agent, findings=[], duration_seconds=duration)

        return self._parse_output(stdout.decode(), agent_name, source_agent, duration)

    def _find_result_event(self, raw: str) -> dict:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            for event in reversed(parsed):
                if isinstance(event, dict) and event.get("type") == "result":
                    return event
            if parsed and isinstance(parsed[-1], dict):
                return parsed[-1]
            return {}
        if isinstance(parsed, dict):
            return parsed
        return {}

    def _parse_output(self, raw: str, agent_name: str, source_agent: str, duration: float) -> ReviewResult:
        try:
            output = self._find_result_event(raw)
            cost = output.get("total_cost_usd", output.get("cost_usd", 0.0))
            num_turns = output.get("num_turns", 0)
            result_str = output.get("result", "")

            logger.info(
                "%s agent: $%.3f, %d turns, stop=%s",
                agent_name, cost, num_turns, output.get("stop_reason", "?"),
            )

            structured = self._extract_structured(result_str)
            if structured:
                findings = self._parse_findings(structured, source_agent)
            else:
                logger.warning("%s agent returned no parseable JSON in result", agent_name)
                findings = []

            return ReviewResult(
                agent_name=source_agent,
                findings=findings,
                raw_cost_usd=cost,
                duration_seconds=duration,
            )
        except (json.JSONDecodeError, TypeError) as e:
            logger.error("%s agent output parse error: %s", agent_name, e)
            return ReviewResult(agent_name=source_agent, findings=[], duration_seconds=duration)

    def _extract_structured(self, result_str: str | dict) -> dict | None:
        """Pull a ``{"findings": [...]}`` dict out of whatever the agent returned.

        Handles five shapes seen in the wild:
          1. whole ``result`` is already the JSON object
          2. whole ``result`` is a JSON array of findings
          3. JSON object wrapped in a ``\u0060\u0060\u0060json`` fence (with prose around it)
          4. JSON array wrapped in a ``\u0060\u0060\u0060json`` fence
          5. a bare JSON value anywhere inside a prose body
        """
        if isinstance(result_str, dict):
            return self._normalize_findings(result_str)
        if not isinstance(result_str, str) or not result_str.strip():
            return None

        # 1 & 2 — whole string is JSON
        try:
            parsed = json.loads(result_str)
            normalized = self._normalize_findings(parsed)
            if normalized is not None:
                return normalized
        except json.JSONDecodeError:
            pass

        # 3 & 4 — JSON inside a code fence. Use raw_decode so we can handle
        # both ``{...}`` and ``[...]`` with balanced braces/brackets, instead
        # of a non-greedy regex that dies on nested closers.
        for fence_match in re.finditer(r"```(?:json)?\s*", result_str):
            start = fence_match.end()
            for opener_offset, _ in self._scan_json_openers(result_str, start):
                normalized = self._try_decode_at(result_str, opener_offset)
                if normalized is not None:
                    return normalized
                break  # only try the first opener immediately after the fence

        # 5 — bare JSON somewhere in prose; try every ``{`` / ``[`` until one
        # decodes to something that looks like a findings payload. Prefer
        # results with a ``findings`` key so we don't accept a random tool
        # result dict.
        best: dict | None = None
        for opener_offset, _ in self._scan_json_openers(result_str, 0):
            normalized = self._try_decode_at(result_str, opener_offset)
            if normalized is None:
                continue
            if "findings" in normalized:
                return normalized
            if best is None:
                best = normalized
        return best

    @staticmethod
    def _scan_json_openers(s: str, start: int):
        """Yield ``(index, char)`` for every ``{`` / ``[`` at or after ``start``."""
        for i in range(start, len(s)):
            c = s[i]
            if c in "{[":
                yield i, c

    @staticmethod
    def _try_decode_at(s: str, offset: int) -> dict | None:
        """Attempt to decode a JSON value starting at ``offset``.

        Returns a normalized findings dict on success, or ``None``."""
        decoder = json.JSONDecoder()
        try:
            parsed, _ = decoder.raw_decode(s, offset)
        except json.JSONDecodeError:
            return None
        return CrossCutRunner._normalize_findings(parsed)

    @staticmethod
    def _normalize_findings(parsed: object) -> dict | None:
        """Coerce a parsed JSON value into ``{"findings": [...]}`` shape."""
        if isinstance(parsed, list):
            return {"findings": parsed}
        if isinstance(parsed, dict):
            if "findings" in parsed and isinstance(parsed["findings"], list):
                return parsed
            # Single finding emitted as a bare object — hoist it into a list.
            if any(k in parsed for k in ("severity", "level", "sev")) and any(
                k in parsed for k in ("title", "summary", "name", "message")
            ):
                return {"findings": [parsed]}
            return None
        return None

    def _parse_findings(self, structured: dict, source_agent: str) -> list[Finding]:
        findings = []
        raw_list = structured.get("findings", [])

        if raw_list and isinstance(raw_list[0], dict):
            logger.debug("%s finding keys: %s", source_agent, list(raw_list[0].keys()))

        for raw in raw_list:
            if not isinstance(raw, dict):
                continue
            try:
                line, end_line = self._extract_line_range(raw)
                file = self._extract_file(raw)
                body = self._extract_body(raw)
                finding = Finding(
                    id=_get(raw, "id") or "UNKNOWN",
                    source_agent=source_agent,
                    severity=Severity(_get_required(raw, "severity", "level", "sev")),
                    # Confidence is a soft signal — default to medium if the
                    # agent forgot it, rather than dropping the whole finding.
                    confidence=Confidence(_get(raw, "confidence", "conf") or "medium"),
                    file=file,
                    line=line,
                    end_line=end_line,
                    title=_get_required(raw, "title", "summary", "name", "message"),
                    body=body,
                    suggestion=_get(
                        raw,
                        "suggestion", "fix", "recommended_fix", "suggested_fix",
                        "recommendation", "remediation", "suggested_action", "action",
                        "mitigation",
                    ),
                )
                findings.append(finding)
            except (KeyError, ValueError) as e:
                logger.warning("Skipping malformed finding from %s: %s (keys: %s)", source_agent, e, list(raw.keys()))
        return findings

    @staticmethod
    def _extract_file(raw: dict) -> str:
        """Pull the primary file path out of the finding dict.

        Cross-cutting agents (especially blast_radius) naturally emit
        multi-file findings via ``affected_files`` / ``files`` lists. The
        Finding model has a single ``file`` slot, so we pick the first
        entry of any list field as the primary and let the rest live in
        the body if the agent included them. Handles:

          - {"file": "src/x.py"}
          - {"path": "src/x.py"}
          - {"files": ["src/x.py", "src/y.py"]}
          - {"affected_files": ["src/x.py", ...]}
          - {"affected_file": "src/x.py"}
          - {"location": "src/x.py:42"}  (strips the line portion)
        """
        # Direct-string aliases.
        direct = _get(raw, "file", "path", "filename", "file_path", "affected_file")
        if isinstance(direct, str) and direct:
            # Some agents emit "file:line" in a single string; peel the line off.
            if ":" in direct and direct.rsplit(":", 1)[-1].isdigit():
                return direct.rsplit(":", 1)[0]
            return direct

        # List-shaped aliases (blast_radius, multi-file quality smells).
        for key in ("files", "affected_files", "paths", "locations"):
            val = raw.get(key)
            if isinstance(val, list) and val:
                first = val[0]
                if isinstance(first, str) and first:
                    return first
                if isinstance(first, dict):
                    # e.g. [{"file": "x.py", "line": 42}]
                    nested = _get(first, "file", "path", "filename")
                    if isinstance(nested, str) and nested:
                        return nested

        # ``location`` is often "file:line" or a dict
        loc = raw.get("location")
        if isinstance(loc, str) and loc:
            return loc.rsplit(":", 1)[0] if ":" in loc else loc
        if isinstance(loc, dict):
            nested = _get(loc, "file", "path", "filename")
            if isinstance(nested, str) and nested:
                return nested

        raise KeyError("file")

    @staticmethod
    def _extract_body(raw: dict) -> str:
        """Pull the finding body out of the dict.

        Composes extra fields the agent sometimes emits (``evidence``,
        ``affected_symbols``, ``callers_at_risk``, etc.) into the body so
        their context isn't lost when the primary ``description`` /
        ``body`` field is absent or thin."""
        primary = _get(raw, "body", "description", "detail", "details", "explanation")
        if not primary:
            raise KeyError("body")

        extras: list[str] = []
        evidence = raw.get("evidence")
        if isinstance(evidence, str) and evidence:
            extras.append(f"**Evidence:** {evidence}")
        elif isinstance(evidence, list) and evidence:
            extras.append("**Evidence:** " + "; ".join(str(e) for e in evidence))

        for label, key in (
            ("Affected symbols", "affected_symbols"),
            ("Callers at risk", "callers_at_risk"),
            ("Related files", "related_files"),
            ("CWE", "cwe"),
        ):
            val = raw.get(key)
            if isinstance(val, list) and val:
                extras.append(f"**{label}:** " + ", ".join(str(v) for v in val))
            elif isinstance(val, str) and val:
                extras.append(f"**{label}:** {val}")

        if extras:
            return f"{primary}\n\n" + "\n".join(extras)
        return primary

    @staticmethod
    def _extract_line_range(raw: dict) -> tuple[int | None, int | None]:
        """Pull line / end_line out of the finding dict.

        Handles several common shapes the LLM emits:
          - {"line": 42}
          - {"line": 42, "end_line": 48}
          - {"lines": 42}
          - {"lines": [42, 48]}
          - {"lines": "42-48"}
          - {"start_line": 42, "end_line": 48}
          - {"line_number": 42}
        """
        line = _get(raw, "line", "start_line", "line_number")
        end_line = _get(raw, "end_line", "endLine", "end")

        lines = raw.get("lines")
        if lines is not None and line is None:
            if isinstance(lines, int):
                line = lines
            elif isinstance(lines, list) and lines:
                line = lines[0] if isinstance(lines[0], int) else None
                if len(lines) > 1 and isinstance(lines[1], int) and end_line is None:
                    end_line = lines[1]
            elif isinstance(lines, str):
                parts = lines.replace("–", "-").split("-", 1)
                try:
                    line = int(parts[0].strip())
                    if len(parts) > 1 and end_line is None:
                        end_line = int(parts[1].strip())
                except ValueError:
                    pass

        return line, end_line

    async def run_agents(
        self,
        repo_path: Path,
        diffs: list[FileDiff],
        mcp_config_path: Path | None,
        enabled_agents: dict[str, bool],
        static_results: dict[str, str],
        model: str = "sonnet",
        max_budget: float = 0.50,
        verbose: bool = False,
        sequential: bool = False,
        stagger_seconds: float = 0.0,
    ) -> list[ReviewResult]:
        """Run all enabled cross-cutting agents, one subprocess each.

        By default agents run in parallel. Pass ``sequential=True`` to run one
        at a time (safest for rate limits). ``stagger_seconds`` adds a delay
        between launches — in sequential mode it's applied after each agent
        finishes; in parallel mode it spaces out the launches.
        """
        agents_to_run = [name for name, enabled in enabled_agents.items() if enabled]

        if not agents_to_run:
            return []

        budget_per_agent = max_budget / len(agents_to_run) if max_budget else 0
        budget_str = f"budget=${budget_per_agent:.2f} each" if budget_per_agent else "no budget cap"
        mode = "sequential" if sequential else "parallel"
        logger.info(
            "Spawning %d cross-cutting agents (%s): %s (%s)",
            len(agents_to_run), mode, agents_to_run, budget_str,
        )

        def _make_coro(name: str):
            return self.run_agent(
                agent_name=name,
                repo_path=repo_path,
                diffs=diffs,
                mcp_config_path=mcp_config_path,
                static_results=static_results,
                model=model,
                max_budget=budget_per_agent,
                verbose=verbose,
            )

        results: list[ReviewResult | BaseException] = []

        if sequential:
            for i, name in enumerate(agents_to_run):
                try:
                    result = await _make_coro(name)
                    results.append(result)
                except BaseException as e:  # noqa: BLE001
                    results.append(e)
                if stagger_seconds > 0 and i < len(agents_to_run) - 1:
                    logger.info("Staggering %.1fs before next cross-cutting agent", stagger_seconds)
                    await asyncio.sleep(stagger_seconds)
        else:
            async def _delayed(idx: int, name: str):
                if stagger_seconds > 0 and idx > 0:
                    await asyncio.sleep(stagger_seconds * idx)
                return await _make_coro(name)

            tasks = [_delayed(i, name) for i, name in enumerate(agents_to_run)]
            gathered = await asyncio.gather(*tasks, return_exceptions=True)
            results.extend(gathered)

        final: list[ReviewResult] = []
        for i, result in enumerate(results):
            if isinstance(result, BaseException):
                _, source_agent = PREFIX_MAP.get(agents_to_run[i], ("UNK", "unknown_agent"))
                logger.error("%s agent raised exception: %s", agents_to_run[i], result)
                final.append(ReviewResult(agent_name=source_agent, findings=[]))
            else:
                final.append(result)

        return final
