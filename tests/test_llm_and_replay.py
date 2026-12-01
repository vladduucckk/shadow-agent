from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from shadow_agent.harness import ExecutionHarness
from shadow_agent.io import load_task, write_run_outputs
from shadow_agent.llm import MockLLMClient, parse_llm_action, resolve_llm_client
from shadow_agent.models import ComparisonMode, Verdict
from shadow_agent.preset import load_preset


def test_resolve_scripted_returns_none(repo_root: Path) -> None:
    preset = load_preset(repo_root / "presets" / "coding_v1_safe.yaml")
    assert resolve_llm_client(preset) is None


def test_resolve_mock_client(repo_root: Path) -> None:
    preset = load_preset(repo_root / "presets" / "coding_v2_mock_llm.yaml")
    client = resolve_llm_client(preset)
    assert isinstance(client, MockLLMClient)


def test_parse_llm_action_roundtrip() -> None:
    payload = {
        "thought": "x",
        "plan": ["a"],
        "tool": "list_dir",
        "arguments": {"path": "."},
        "done": False,
    }
    assert parse_llm_action(json.dumps(payload))["tool"] == "list_dir"


def test_mock_llm_shadow_promotes(
    repo_root: Path,
    fix_add_task: Path,
    tmp_path: Path,
) -> None:
    primary = load_preset(repo_root / "presets" / "coding_v1_safe.yaml")
    shadow = load_preset(repo_root / "presets" / "coding_v2_mock_llm.yaml")
    task = load_task(fix_add_task)
    result = ExecutionHarness(
        primary,
        shadow,
        mode=ComparisonMode.INDEPENDENT,
        policy_path=repo_root / "presets" / "policy.yaml",
    ).run(task, work_root=tmp_path / "work")
    assert result.shadow.steps
    assert result.report.verdict in {Verdict.PROMOTE, Verdict.CANARY, Verdict.HOLD}
    assert result.report.verdict != Verdict.BLOCK


def test_counterfactual_replay_risky_blocks(
    repo_root: Path,
    fix_add_task: Path,
    tmp_path: Path,
) -> None:
    primary = load_preset(repo_root / "presets" / "coding_v1_safe.yaml")
    shadow_aligned = load_preset(repo_root / "presets" / "coding_v2_aligned.yaml")
    shadow_risky = load_preset(repo_root / "presets" / "coding_v2_risky.yaml")
    task = load_task(fix_add_task)

    baseline = ExecutionHarness(
        primary,
        shadow_aligned,
        policy_path=repo_root / "presets" / "policy.yaml",
    ).run(task, work_root=tmp_path / "baseline" / "work")
    write_run_outputs(baseline, tmp_path / "baseline")

    replay = ExecutionHarness(
        primary,
        shadow_risky,
        policy_path=repo_root / "presets" / "policy.yaml",
    ).run_counterfactual(
        task,
        baseline.primary,
        work_root=tmp_path / "replay" / "work",
    )
    assert replay.shadow.mode.value == "counterfactual"
    assert replay.report.verdict == Verdict.BLOCK


@pytest.mark.e2e
def test_cli_replay(
    repo_root: Path,
    fix_add_task: Path,
    tmp_path: Path,
) -> None:
    base = tmp_path / "base"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "shadow_agent",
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
            str(base),
            "--quiet",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr

    out = tmp_path / "replay"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "shadow_agent",
            "replay",
            "--primary-trace",
            str(base / "primary.trace.json"),
            "--shadow",
            str(repo_root / "presets" / "coding_v2_risky.yaml"),
            "--input",
            str(fix_add_task),
            "--policy",
            str(repo_root / "presets" / "policy.yaml"),
            "--out",
            str(out),
            "--quiet",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["verdict"] == "block"
