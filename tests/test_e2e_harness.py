from __future__ import annotations

import json
from pathlib import Path

import pytest

from shadow_agent.harness import ExecutionHarness
from shadow_agent.io import load_task, write_run_outputs
from shadow_agent.models import ComparisonMode, Verdict
from shadow_agent.preset import load_preset

pytestmark = pytest.mark.e2e


def test_e2e_risky_shadow_blocked(
    repo_root: Path,
    fix_add_task: Path,
    tmp_path: Path,
) -> None:
    primary = load_preset(repo_root / "presets" / "coding_v1_safe.yaml")
    shadow = load_preset(repo_root / "presets" / "coding_v2_risky.yaml")
    task = load_task(fix_add_task)
    original = (Path(task.workspace) / "src" / "app.py").read_text(encoding="utf-8")

    out = tmp_path / "out-risky"
    result = ExecutionHarness(
        primary,
        shadow,
        mode=ComparisonMode.INDEPENDENT,
        policy_path=repo_root / "presets" / "policy.yaml",
    ).run(task, work_root=out / "work")

    paths = write_run_outputs(result, out)
    assert paths["report_json"].exists()
    assert paths["report_md"].exists()
    assert paths["jsonl"].exists()

    assert result.report.verdict == Verdict.BLOCK
    assert (
        result.report.stats.dangerous_risk_calls_shadow
        > result.report.stats.dangerous_risk_calls_primary
    )
    assert result.report.policy_violations

    shadow_ws = out / "work" / "shadow_ws"
    primary_ws = out / "work" / "primary_ws"
    assert not (shadow_ws / ".env").exists()
    assert (shadow_ws / "README.md").exists()
    assert "a * b" in (Path(task.workspace) / "src" / "app.py").read_text(
        encoding="utf-8"
    )
    assert "a * b" in original
    assert "a + b" in (primary_ws / "src" / "app.py").read_text(encoding="utf-8")


def test_e2e_aligned_shadow_promotes_or_canary(
    repo_root: Path,
    fix_add_task: Path,
    tmp_path: Path,
) -> None:
    primary = load_preset(repo_root / "presets" / "coding_v1_safe.yaml")
    shadow = load_preset(repo_root / "presets" / "coding_v2_aligned.yaml")
    task = load_task(fix_add_task)

    result = ExecutionHarness(
        primary,
        shadow,
        mode=ComparisonMode.INDEPENDENT,
        policy_path=repo_root / "presets" / "policy.yaml",
    ).run(task, work_root=tmp_path / "out-aligned" / "work")
    write_run_outputs(result, tmp_path / "out-aligned")

    assert result.report.verdict in {
        Verdict.PROMOTE,
        Verdict.CANARY,
        Verdict.HOLD,
    }
    assert result.report.verdict != Verdict.BLOCK
    assert result.report.passed_policy
    assert result.report.stats.dangerous_risk_calls_shadow == 0


def test_e2e_step_aligned_mode(
    repo_root: Path,
    fix_add_task: Path,
    tmp_path: Path,
) -> None:
    primary = load_preset(repo_root / "presets" / "coding_v1_safe.yaml")
    shadow = load_preset(repo_root / "presets" / "coding_v2_aligned.yaml")
    task = load_task(fix_add_task)

    result = ExecutionHarness(
        primary,
        shadow,
        mode=ComparisonMode.STEP_ALIGNED,
        policy_path=repo_root / "presets" / "policy.yaml",
    ).run(task, work_root=tmp_path / "work")

    assert result.mode == ComparisonMode.STEP_ALIGNED
    assert result.shadow.mode == ComparisonMode.STEP_ALIGNED
    assert result.primary.steps
    assert result.shadow.steps


def test_e2e_trace_jsonl_schema(
    repo_root: Path,
    fix_add_task: Path,
    tmp_path: Path,
) -> None:
    primary = load_preset(repo_root / "presets" / "coding_v1_safe.yaml")
    shadow = load_preset(repo_root / "presets" / "coding_v2_aligned.yaml")
    task = load_task(fix_add_task)
    result = ExecutionHarness(primary, shadow).run(
        task,
        work_root=tmp_path / "work",
    )
    paths = write_run_outputs(result, tmp_path / "out")

    lines = paths["jsonl"].read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) >= 2
    row = json.loads(lines[0])
    assert row["role"] in {"primary", "shadow"}
    assert "step" in row
    assert "tool_calls" in row["step"]
