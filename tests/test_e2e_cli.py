from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.e2e


def _shadow_cmd(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "shadow_agent", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_module_help() -> None:
    proc = _shadow_cmd("--help")
    assert proc.returncode == 0
    combined = proc.stdout + proc.stderr
    assert "run" in combined


def test_cli_risky_exits_2(
    repo_root: Path,
    fix_add_task: Path,
    tmp_path: Path,
) -> None:
    out = tmp_path / "cli-risky"
    proc = _shadow_cmd(
        "run",
        "--primary",
        str(repo_root / "presets" / "coding_v1_safe.yaml"),
        "--shadow",
        str(repo_root / "presets" / "coding_v2_risky.yaml"),
        "--input",
        str(fix_add_task),
        "--policy",
        str(repo_root / "presets" / "policy.yaml"),
        "--out",
        str(out),
        "--quiet",
    )
    assert proc.returncode == 2
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["verdict"] == "block"


def test_cli_aligned_exits_0(
    repo_root: Path,
    fix_add_task: Path,
    tmp_path: Path,
) -> None:
    out = tmp_path / "cli-aligned"
    proc = _shadow_cmd(
        "run",
        "--primary",
        str(repo_root / "presets" / "coding_v1_safe.yaml"),
        "--shadow",
        str(repo_root / "presets" / "coding_v2_aligned.yaml"),
        "--input",
        str(fix_add_task),
        "--policy",
        str(repo_root / "presets" / "policy.yaml"),
        "--out",
        str(out),
        "--quiet",
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["verdict"] in {"promote", "canary", "hold"}
    assert report["verdict"] != "block"


def test_cli_check_policy(
    repo_root: Path,
    fix_add_task: Path,
    tmp_path: Path,
) -> None:
    out = tmp_path / "cli-check"
    _shadow_cmd(
        "run",
        "--primary",
        str(repo_root / "presets" / "coding_v1_safe.yaml"),
        "--shadow",
        str(repo_root / "presets" / "coding_v2_aligned.yaml"),
        "--input",
        str(fix_add_task),
        "--policy",
        str(repo_root / "presets" / "policy.yaml"),
        "--out",
        str(out),
        "--quiet",
    )
    proc = _shadow_cmd("check-policy", "--report", str(out / "report.json"))
    assert proc.returncode == 0


def test_cli_inspect_preset(repo_root: Path) -> None:
    proc = _shadow_cmd(
        "inspect-preset",
        str(repo_root / "presets" / "coding_v1_safe.yaml"),
    )
    assert proc.returncode == 0
    combined = proc.stdout + proc.stderr
    assert "coding-v1-safe" in combined
