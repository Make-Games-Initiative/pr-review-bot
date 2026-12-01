"""Tests for language detection and master assignment."""

from pr_review.orchestrator.diff_parser import DiffHunk, FileDiff, parse_diff
from pr_review.orchestrator.language_detect import MasterAssignment, detect_masters


def _make_diff(path: str, lines: list[str] | None = None, status: str = "modified") -> FileDiff:
    """Helper to create a FileDiff for testing."""
    hunk_lines = lines or ["+# placeholder"]
    return FileDiff(
        old_path=path if status != "added" else None,
        new_path=path,
        status=status,
        hunks=[
            DiffHunk(
                old_start=1,
                old_count=1,
                new_start=1,
                new_count=len(hunk_lines),
                header="",
                lines=hunk_lines,
            )
        ],
    )


class TestDetectMasters:
    def test_python_file(self):
        diffs = [_make_diff("src/main.py")]
        masters = detect_masters(diffs)
        names = [m.master_name for m in masters]
        assert "python" in names

    def test_typescript_file(self):
        diffs = [_make_diff("src/app.ts")]
        masters = detect_masters(diffs)
        names = [m.master_name for m in masters]
        assert "typescript" in names

    def test_tsx_triggers_both_typescript_and_react(self):
        diffs = [_make_diff("src/App.tsx")]
        masters = detect_masters(diffs)
        names = [m.master_name for m in masters]
        assert "typescript" in names
        assert "react" in names

    def test_jsx_triggers_react(self):
        diffs = [_make_diff("src/App.jsx")]
        masters = detect_masters(diffs)
        names = [m.master_name for m in masters]
        assert "react" in names

    def test_rust_file(self):
        diffs = [_make_diff("src/lib.rs")]
        masters = detect_masters(diffs)
        names = [m.master_name for m in masters]
        assert "rust" in names

    def test_wgsl_triggers_webgpu(self):
        diffs = [_make_diff("shaders/compute.wgsl")]
        masters = detect_masters(diffs)
        names = [m.master_name for m in masters]
        assert "webgpu" in names

    def test_cdk_import_triggers_overlay(self):
        diffs = [
            _make_diff(
                "infra/stack.ts",
                ["+import * as cdk from 'aws-cdk-lib';", "+import { Construct } from 'constructs';"],
            )
        ]
        masters = detect_masters(diffs)
        names = [m.master_name for m in masters]
        assert "typescript" in names
        assert "aws_cdk" in names

    def test_python_cdk_import_triggers_overlay(self):
        diffs = [
            _make_diff("infra/stack.py", ["+from aws_cdk import Stack, aws_s3"])
        ]
        masters = detect_masters(diffs)
        names = [m.master_name for m in masters]
        assert "python" in names
        assert "aws_cdk" in names

    def test_webgpu_import_triggers_overlay(self):
        diffs = [
            _make_diff("src/renderer.ts", ["+const device: GPUDevice = await adapter.requestDevice();"])
        ]
        masters = detect_masters(diffs)
        names = [m.master_name for m in masters]
        assert "typescript" in names
        assert "webgpu" in names

    def test_deleted_files_skipped(self):
        diffs = [_make_diff("src/old.py", status="deleted")]
        masters = detect_masters(diffs)
        assert masters == []

    def test_no_master_for_unknown_extension(self):
        diffs = [_make_diff("data/config.xml")]
        masters = detect_masters(diffs)
        assert masters == []

    def test_multi_language_diff(self, sample_diff: str):
        diffs = parse_diff(sample_diff)
        masters = detect_masters(diffs)
        names = [m.master_name for m in masters]
        assert "python" in names
        assert "typescript" in names
        assert "react" in names
        assert "rust" in names
        assert "aws_cdk" in names  # infra/stack.ts imports aws-cdk-lib

    def test_files_assigned_correctly(self):
        diffs = [
            _make_diff("a.py"),
            _make_diff("b.py"),
            _make_diff("c.ts"),
        ]
        masters = detect_masters(diffs)
        py_master = next(m for m in masters if m.master_name == "python")
        ts_master = next(m for m in masters if m.master_name == "typescript")
        assert len(py_master.files) == 2
        assert len(ts_master.files) == 1
