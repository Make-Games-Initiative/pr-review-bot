"""Generate MCP configuration files for Claude Code subprocesses."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

# Pinned so reviews do not pick up an unreviewed release; bump deliberately.
CONTEXT7_MCP_PACKAGE = "@upstash/context7-mcp@1.0.14"


def _find_srclight_binary() -> str:
    """Find the srclight binary, preferring the one in the current venv."""
    import shutil
    found = shutil.which("srclight")
    if found:
        return found
    # Fallback: check common locations
    for path in [
        Path(sys.prefix) / "bin" / "srclight",
        Path.home() / ".local" / "bin" / "srclight",
    ]:
        if path.exists():
            return str(path)
    return "srclight"  # hope it's in PATH


def generate_mcp_config(
    srclight_db_path: Path | None = None,
    include_context7: bool = True,
    srclight_binary: str | None = None,
) -> dict:
    """Generate an MCP config dict for Claude Code --mcp-config.

    Args:
        srclight_db_path: Path to the srclight index.db file. If None, srclight is omitted.
        include_context7: Whether to include the Context7 MCP server.
        srclight_binary: Path to the srclight binary.

    Returns:
        MCP config dict ready to be serialized to JSON.
    """
    servers: dict = {}

    if srclight_db_path is not None:
        binary = srclight_binary or _find_srclight_binary()
        servers["srclight"] = {
            "command": binary,
            "args": ["serve", "--db", str(srclight_db_path), "--transport", "stdio"],
        }

    if include_context7:
        servers["context7"] = {
            "command": "npx",
            "args": ["-y", CONTEXT7_MCP_PACKAGE],
        }

    return {"mcpServers": servers}


def write_mcp_config(config: dict, output_dir: Path | None = None) -> Path:
    """Write MCP config to a temporary JSON file and return its path.

    Args:
        config: MCP config dict from generate_mcp_config().
        output_dir: Directory for the temp file. Uses system temp if None.

    Returns:
        Path to the written JSON file.
    """
    if output_dir:
        output_dir.mkdir(parents=True, exist_ok=True)

    fd, path = tempfile.mkstemp(
        suffix=".json",
        prefix="mcp-config-",
        dir=output_dir,
    )
    with open(fd, "w") as f:
        json.dump(config, f, indent=2)

    return Path(path)
