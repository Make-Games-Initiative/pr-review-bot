"""Tests for MCP config generation."""

import json
from pathlib import Path

from pr_review.indexing.mcp_config import generate_mcp_config, write_mcp_config


class TestGenerateMcpConfig:
    def test_full_config(self, tmp_path: Path):
        db_path = tmp_path / ".srclight" / "index.db"
        config = generate_mcp_config(srclight_db_path=db_path, include_context7=True)

        assert "srclight" in config["mcpServers"]
        assert "context7" in config["mcpServers"]

        sl = config["mcpServers"]["srclight"]
        assert "srclight" in sl["command"]
        assert "--db" in sl["args"]
        assert str(db_path) in sl["args"]
        assert "--transport" in sl["args"]
        assert "stdio" in sl["args"]

    def test_without_srclight(self):
        config = generate_mcp_config(srclight_db_path=None, include_context7=True)
        assert "srclight" not in config["mcpServers"]
        assert "context7" in config["mcpServers"]

    def test_without_context7(self, tmp_path: Path):
        db_path = tmp_path / "index.db"
        config = generate_mcp_config(srclight_db_path=db_path, include_context7=False)
        assert "srclight" in config["mcpServers"]
        assert "context7" not in config["mcpServers"]

    def test_empty_config(self):
        config = generate_mcp_config(srclight_db_path=None, include_context7=False)
        assert config["mcpServers"] == {}


class TestWriteMcpConfig:
    def test_writes_json_file(self, tmp_path: Path):
        config = generate_mcp_config(srclight_db_path=None, include_context7=True)
        path = write_mcp_config(config, output_dir=tmp_path)

        assert path.exists()
        assert path.suffix == ".json"

        with open(path) as f:
            loaded = json.load(f)
        assert loaded == config

    def test_writes_to_system_temp(self):
        config = {"mcpServers": {}}
        path = write_mcp_config(config)
        assert path.exists()
        path.unlink()  # cleanup
