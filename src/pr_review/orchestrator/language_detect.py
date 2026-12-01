"""Detect which Language Masters to spawn based on file extensions and import patterns."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pr_review.orchestrator.diff_parser import FileDiff

# Base extension → master mapping.
# tsx/jsx trigger both their own master AND the typescript master.
EXTENSION_TO_MASTERS: dict[str, list[str]] = {
    ".py": ["python"],
    ".pyi": ["python"],
    ".ts": ["typescript"],
    ".mts": ["typescript"],
    ".cts": ["typescript"],
    ".tsx": ["typescript", "react"],
    ".jsx": ["react"],
    ".rs": ["rust"],
    ".wgsl": ["webgpu"],
}

# Import patterns that trigger overlay masters (run in addition to the base language master).
OVERLAY_MASTERS: dict[str, list[re.Pattern]] = {
    "aws_cdk": [
        re.compile(r"""from\s+['"]aws-cdk"""),
        re.compile(r"from\s+aws_cdk"),
        re.compile(r"import\s+\*\s+as\s+\w+\s+from\s+['\"]aws-cdk-lib['\"]"),
        re.compile(r"import\s+{[^}]*}\s+from\s+['\"]aws-cdk-lib[/'\"]"),
        re.compile(r"from\s+constructs\s+import"),
    ],
    "webgpu": [
        re.compile(r"GPUDevice|GPUBuffer|GPURenderPipeline|GPUComputePipeline"),
        re.compile(r"navigator\.gpu"),
        re.compile(r"@webgpu"),
    ],
}


@dataclass
class MasterAssignment:
    """Assignment of files to a specific Language Master."""

    master_name: str
    files: list[FileDiff] = field(default_factory=list)


def _get_diff_content(diff: FileDiff) -> str:
    """Extract all added/modified line content from a diff for import scanning."""
    parts = []
    for hunk in diff.hunks:
        for line in hunk.lines:
            if line.startswith("+") or line.startswith(" "):
                parts.append(line[1:] if line else "")
    return "\n".join(parts)


def _check_overlay_patterns(diff: FileDiff, patterns: list[re.Pattern]) -> bool:
    """Check if any overlay import pattern matches the diff content."""
    content = _get_diff_content(diff)
    return any(p.search(content) for p in patterns)


def detect_masters(diffs: list[FileDiff]) -> list[MasterAssignment]:
    """Determine which Language Masters to spawn and which files each gets.

    Rules:
    - Each file's extension maps to one or more base masters.
    - Overlay masters (aws_cdk, webgpu) trigger if import patterns match.
    - A .tsx file produces both a 'typescript' and a 'react' MasterAssignment.
    - Deleted files are skipped (nothing to review in the new code).
    """
    assignments: dict[str, MasterAssignment] = {}

    for diff in diffs:
        if diff.status == "deleted":
            continue

        ext = diff.extension
        base_masters = EXTENSION_TO_MASTERS.get(ext, [])

        # Assign to base masters
        for master in base_masters:
            if master not in assignments:
                assignments[master] = MasterAssignment(master_name=master)
            assignments[master].files.append(diff)

        # Check overlay patterns
        for overlay_name, patterns in OVERLAY_MASTERS.items():
            if overlay_name not in assignments or diff not in assignments.get(overlay_name, MasterAssignment(master_name="")).files:
                if _check_overlay_patterns(diff, patterns):
                    if overlay_name not in assignments:
                        assignments[overlay_name] = MasterAssignment(master_name=overlay_name)
                    if diff not in assignments[overlay_name].files:
                        assignments[overlay_name].files.append(diff)

    return [a for a in assignments.values() if a.files]
