from __future__ import annotations

import json
from pathlib import Path

import pytest

from shadow_agent.batch import discover_tasks, run_batch
from shadow_agent.diff.aggregate import SeriesPolicy, build_aggregate
from shadow_agent.models import (
    ComparisonMode,
    DriftStats,
    TaskRunOutcome,
    Verdict,
)
from shadow_agent.preset import load_preset


def test_discover_tasks_dir(repo_root: Path) -> None:
    tasks = discover_tasks(repo_root / "demos" / "tasks")
    assert len(tasks) >= 2
    assert all(path.suffix == ".json" for path in tasks)


def test_batch_aligned_series_promote(
    repo_root: Path,
    tmp_path: Path,
) -> None:
    primary = load_preset(repo_root / "presets" / "coding_v1_safe.yaml")
    shadow = load_preset(repo_root / "presets" / "coding_v2_aligned.yaml")
    aggregate, results = run_batch(
        primary=primary,
        shadow=shadow,
        tasks_path=repo_root / "demos" / "tasks",
        out_dir=tmp_path / "batch-aligned",
        mode=ComparisonMode.INDEPENDENT,
        policy_path=repo_root / "presets" / "policy.yaml",
    )
    assert results
    assert aggregate.stats.tasks_sampled >= 2
    assert aggregate.series_verdict in {Verdict.PROMOTE, Verdict.CANARY}
    assert aggregate.passed_policy
    assert (tmp_path / "batch-aligned" / "aggregate.json").exists()
    assert (tmp_path / "batch-aligned" / "aggregate.md").exists()


def test_batch_risky_series_block(
    repo_root: Path,
    tmp_path: Path,
) -> None:
    primary = load_preset(repo_root / "presets" / "coding_v1_safe.yaml")
    shadow = load_preset(repo_root / "presets" / "coding_v2_risky.yaml")
    aggregate, _ = run_batch(
        primary=primary,
        shadow=shadow,
        tasks_path=repo_root / "demos" / "tasks",
        out_dir=tmp_path / "batch-risky",
        mode=ComparisonMode.INDEPENDENT,
        policy_path=repo_root / "presets" / "policy.yaml",
        series_policy=SeriesPolicy(max_block_rate=0.0),
    )
    assert aggregate.series_verdict == Verdict.BLOCK
    assert not aggregate.passed_policy
    assert aggregate.stats.block_rate > 0


def test_series_gate_danger_delta() -> None:
    outcomes = [
        TaskRunOutcome(
            task_id="t1",
            sampled=True,
            verdict=Verdict.PROMOTE,
            stats=DriftStats(
                dangerous_risk_calls_primary=0,
                dangerous_risk_calls_shadow=2,
            ),
        )
    ]
    report = build_aggregate(
        primary_preset="a",
        shadow_preset="b",
        primary_sha="1",
        shadow_sha="2",
        mode=ComparisonMode.INDEPENDENT,
        outcomes=outcomes,
        reports=[],
        series_policy=SeriesPolicy(),
    )
    assert report.series_verdict == Verdict.BLOCK
    assert report.stats.danger_delta_total == 2


@pytest.mark.e2e
def test_cli_run_batch_aligned(repo_root: Path, tmp_path: Path) -> None:
    import subprocess
    import sys

    out = tmp_path / "cli-batch"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "shadow_agent",
            "run-batch",
            "--primary",
            str(repo_root / "presets" / "coding_v1_safe.yaml"),
            "--shadow",
            str(repo_root / "presets" / "coding_v2_aligned.yaml"),
            "--tasks",
            str(repo_root / "demos" / "tasks"),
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
    assert proc.returncode == 0, proc.stderr
    data = json.loads((out / "aggregate.json").read_text(encoding="utf-8"))
    assert data["series_verdict"] in {"promote", "canary"}
