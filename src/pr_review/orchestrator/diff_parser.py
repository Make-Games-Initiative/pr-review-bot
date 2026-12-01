"""Parse unified diff output into structured per-file, per-hunk data."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

EXTENSION_TO_LANGUAGE: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".jsx": "jsx",
    ".rs": "rust",
    ".wgsl": "webgpu",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".md": "markdown",
    ".css": "css",
    ".scss": "scss",
    ".html": "html",
    ".sql": "sql",
    ".sh": "shell",
    ".bash": "shell",
    ".zsh": "shell",
    ".dockerfile": "docker",
}

HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")


@dataclass
class DiffHunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    header: str
    lines: list[str] = field(default_factory=list)

    @property
    def added_lines(self) -> list[tuple[int, str]]:
        """Return (line_number_in_new_file, content) for added lines."""
        result = []
        new_line = self.new_start
        for raw in self.lines:
            if raw.startswith("+"):
                result.append((new_line, raw[1:]))
                new_line += 1
            elif raw.startswith("-"):
                pass  # deleted line, no new line number
            else:
                new_line += 1
        return result

    @property
    def new_line_range(self) -> tuple[int, int]:
        """Return (start, end) line range in the new file."""
        return (self.new_start, self.new_start + self.new_count - 1)


@dataclass
class FileDiff:
    old_path: str | None  # None for new files
    new_path: str
    status: str  # "added", "modified", "deleted", "renamed"
    hunks: list[DiffHunk] = field(default_factory=list)

    @property
    def extension(self) -> str:
        path = self.new_path or self.old_path or ""
        dot = path.rfind(".")
        return path[dot:].lower() if dot >= 0 else ""

    @property
    def language(self) -> str | None:
        return EXTENSION_TO_LANGUAGE.get(self.extension)

    @property
    def filename(self) -> str:
        return (self.new_path or self.old_path or "").rsplit("/", 1)[-1]

    def lines_in_diff(self, line: int) -> bool:
        """Check if a line number (in the new file) falls within any hunk."""
        return any(h.new_start <= line <= h.new_start + h.new_count - 1 for h in self.hunks)


def parse_diff(diff_text: str) -> list[FileDiff]:
    """Parse a unified diff string into a list of FileDiff objects."""
    files: list[FileDiff] = []
    current_file: FileDiff | None = None
    current_hunk: DiffHunk | None = None
    lines = diff_text.splitlines()
    i = 0

    while i < len(lines):
        line = lines[i]

        # Detect file header
        if line.startswith("diff --git "):
            # Save previous file
            if current_hunk and current_file:
                current_file.hunks.append(current_hunk)
            if current_file:
                files.append(current_file)
            current_hunk = None

            # Parse a/path b/path
            parts = line.split(" ")
            a_path = parts[2][2:] if len(parts) > 2 else ""
            b_path = parts[3][2:] if len(parts) > 3 else ""
            current_file = FileDiff(old_path=a_path, new_path=b_path, status="modified")
            i += 1
            continue

        if current_file is None:
            i += 1
            continue

        # Detect file status
        if line.startswith("new file"):
            current_file.status = "added"
            current_file.old_path = None
            i += 1
            continue
        if line.startswith("deleted file"):
            current_file.status = "deleted"
            i += 1
            continue
        if line.startswith("similarity index") or line.startswith("rename from"):
            current_file.status = "renamed"
            i += 1
            continue
        if line.startswith("rename to "):
            current_file.new_path = line[len("rename to "):]
            i += 1
            continue

        # Skip --- and +++ headers
        if line.startswith("--- ") or line.startswith("+++ "):
            i += 1
            continue

        # Detect hunk header
        hunk_match = HUNK_HEADER_RE.match(line)
        if hunk_match:
            if current_hunk:
                current_file.hunks.append(current_hunk)
            current_hunk = DiffHunk(
                old_start=int(hunk_match.group(1)),
                old_count=int(hunk_match.group(2) or "1"),
                new_start=int(hunk_match.group(3)),
                new_count=int(hunk_match.group(4) or "1"),
                header=hunk_match.group(5).strip(),
            )
            i += 1
            continue

        # Collect hunk lines
        if current_hunk is not None and (
            line.startswith("+") or line.startswith("-") or line.startswith(" ") or line == ""
        ):
            current_hunk.lines.append(line)
            i += 1
            continue

        # Binary or other metadata lines
        i += 1

    # Flush remaining
    if current_hunk and current_file:
        current_file.hunks.append(current_hunk)
    if current_file:
        files.append(current_file)

    return files


def hunks_for_language(diffs: list[FileDiff], language: str) -> list[FileDiff]:
    """Filter diffs to only include files matching a given language."""
    return [d for d in diffs if d.language == language]


def format_hunks_for_prompt(diffs: list[FileDiff]) -> str:
    """Format a list of FileDiff objects as a readable diff for inclusion in a prompt."""
    parts: list[str] = []
    for fd in diffs:
        status_label = f" ({fd.status})" if fd.status != "modified" else ""
        parts.append(f"### {fd.new_path}{status_label}")
        for hunk in fd.hunks:
            header_ctx = f" {hunk.header}" if hunk.header else ""
            parts.append(f"@@ -{hunk.old_start},{hunk.old_count} +{hunk.new_start},{hunk.new_count} @@{header_ctx}")
            for line in hunk.lines:
                parts.append(line)
        parts.append("")
    return "\n".join(parts)
