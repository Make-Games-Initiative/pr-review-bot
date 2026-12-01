"""Tests for unified diff parsing."""

from pr_review.orchestrator.diff_parser import (
    FileDiff,
    format_hunks_for_prompt,
    hunks_for_language,
    parse_diff,
)


class TestParseDiff:
    def test_parses_multi_file_diff(self, sample_diff: str):
        files = parse_diff(sample_diff)
        assert len(files) == 5
        paths = [f.new_path for f in files]
        assert "src/api/handler.py" in paths
        assert "src/components/UserForm.tsx" in paths
        assert "lib/compute.rs" in paths
        assert "infra/stack.ts" in paths
        assert "README.md" in paths

    def test_detects_new_file(self, sample_diff: str):
        files = parse_diff(sample_diff)
        handler = next(f for f in files if f.new_path == "src/api/handler.py")
        assert handler.status == "added"
        assert handler.old_path is None

    def test_detects_modified_file(self, sample_diff: str):
        files = parse_diff(sample_diff)
        form = next(f for f in files if f.new_path == "src/components/UserForm.tsx")
        assert form.status == "modified"

    def test_file_extension(self, sample_diff: str):
        files = parse_diff(sample_diff)
        handler = next(f for f in files if f.new_path == "src/api/handler.py")
        assert handler.extension == ".py"
        form = next(f for f in files if f.new_path == "src/components/UserForm.tsx")
        assert form.extension == ".tsx"

    def test_file_language(self, sample_diff: str):
        files = parse_diff(sample_diff)
        handler = next(f for f in files if f.new_path == "src/api/handler.py")
        assert handler.language == "python"
        compute = next(f for f in files if f.new_path == "lib/compute.rs")
        assert compute.language == "rust"
        form = next(f for f in files if f.new_path == "src/components/UserForm.tsx")
        assert form.language == "tsx"

    def test_hunk_parsing(self, sample_diff: str):
        files = parse_diff(sample_diff)
        compute = next(f for f in files if f.new_path == "lib/compute.rs")
        assert len(compute.hunks) == 1
        hunk = compute.hunks[0]
        assert hunk.old_start == 10
        assert hunk.new_start == 10
        # Check that added lines are captured
        added = hunk.added_lines
        assert any("divide" in line for _, line in added)

    def test_lines_in_diff(self, sample_diff: str):
        files = parse_diff(sample_diff)
        compute = next(f for f in files if f.new_path == "lib/compute.rs")
        hunk = compute.hunks[0]
        start, end = hunk.new_line_range
        assert compute.lines_in_diff(start)
        assert compute.lines_in_diff(end)
        assert not compute.lines_in_diff(1)  # Before hunk

    def test_hunks_for_language(self, sample_diff: str):
        files = parse_diff(sample_diff)
        python_files = hunks_for_language(files, "python")
        assert len(python_files) == 1
        assert python_files[0].new_path == "src/api/handler.py"

        rust_files = hunks_for_language(files, "rust")
        assert len(rust_files) == 1
        assert rust_files[0].new_path == "lib/compute.rs"

    def test_format_hunks_for_prompt(self, sample_diff: str):
        files = parse_diff(sample_diff)
        python_files = hunks_for_language(files, "python")
        formatted = format_hunks_for_prompt(python_files)
        assert "### src/api/handler.py" in formatted
        assert "(added)" in formatted
        assert "create_user" in formatted

    def test_empty_diff(self):
        files = parse_diff("")
        assert files == []

    def test_rename_detection(self):
        diff = """diff --git a/old_name.py b/new_name.py
similarity index 95%
rename from old_name.py
rename to new_name.py
--- a/old_name.py
+++ b/new_name.py
@@ -1,3 +1,3 @@
-old_content = True
+new_content = True
"""
        files = parse_diff(diff)
        assert len(files) == 1
        assert files[0].status == "renamed"
        assert files[0].new_path == "new_name.py"
