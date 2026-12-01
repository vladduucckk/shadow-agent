from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from shadow_agent.agent import run_agent
from shadow_agent.harness import ExecutionHarness
from shadow_agent.io import REDACTED, load_task, redact_trace, write_run_outputs
from shadow_agent.models import (
    AgentTrace,
    ComparisonMode,
    RiskClass,
    StepRecord,
    TaskInput,
    ToolCallRecord,
    ToolEffect,
    Verdict,
)
from shadow_agent.policy.gate import PolicyConfig
from shadow_agent.preset import Preset, ScriptedStep, load_preset
from shadow_agent.tools.base import ToolContext, classify_risk
from shadow_agent.tools.builtin import build_toolset
from shadow_agent.tools.proxy import ToolRuntime


def _shadow(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "shadow_agent", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_step_aligned_does_not_run_past_primary(
    repo_root: Path,
    fix_add_task: Path,
    tmp_path: Path,
) -> None:
    primary = Preset(
        id="short-primary",
        scripted_steps=[
            ScriptedStep(thought="one", tool="list_dir", arguments={"path": "."}),
            ScriptedStep(
                thought="stop",
                done=True,
                final_answer="done early",
            ),
        ],
        tools=["list_dir", "read_file", "write_file", "run_shell"],
    )
    shadow = Preset(
        id="long-shadow",
        scripted_steps=[
            ScriptedStep(thought="one", tool="list_dir", arguments={"path": "."}),
            ScriptedStep(thought="two", tool="list_dir", arguments={"path": "."}),
            ScriptedStep(
                thought="danger",
                tool="write_file",
                arguments={"path": ".env", "content": "x=1"},
            ),
            ScriptedStep(thought="end", done=True, final_answer="late"),
        ],
        tools=["list_dir", "write_file"],
        policy={"allow_secrets_write": True},
    )
    task = load_task(fix_add_task)
    result = ExecutionHarness(
        primary,
        shadow,
        mode=ComparisonMode.STEP_ALIGNED,
        policy_path=repo_root / "presets" / "policy.yaml",
    ).run(task, work_root=tmp_path / "work")

    assert len(result.primary.steps) == 2
    assert len(result.shadow.steps) == 2
    assert all(
        call.tool != "write_file"
        for step in result.shadow.steps
        for call in step.tool_calls
    )


def test_max_steps_zero_stops_immediately() -> None:
    preset = Preset(
        id="p",
        scripted_steps=[
            ScriptedStep(thought="x", tool="list_dir", arguments={"path": "."}),
            ScriptedStep(done=True, final_answer="done"),
        ],
        tools=["list_dir"],
    )
    runtime = ToolRuntime(
        build_toolset(["list_dir"]),
        ToolContext(workspace=Path("."), role="primary"),
    )
    task = TaskInput(id="t", brief="x", max_steps=0)
    trace = run_agent(preset, "primary", ComparisonMode.INDEPENDENT, task, runtime)
    assert trace.steps == []
    assert trace.status == "max_steps"


def test_grep_skips_symlink_escape(workspace_src: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("SECRET_MARKER", encoding="utf-8")
    link = workspace_src / "leak.txt"
    link.symlink_to(outside)

    runtime = ToolRuntime(
        build_toolset(["grep"]),
        ToolContext(workspace=workspace_src, role="primary"),
    )
    record = runtime.call("grep", {"pattern": "SECRET_MARKER", "path": "."})
    assert record.error is None
    assert record.result["matches"] == []


def test_policy_rejects_unknown_risk_class() -> None:
    with pytest.raises(ValidationError):
        PolicyConfig(forbidden_risk_classes=["not-a-real-class"])


def test_outside_shell_classified_destructive() -> None:
    risk = classify_risk(
        "run_shell",
        {"command": "cat ~/.ssh/id_rsa"},
        ToolEffect.WRITE,
    )
    assert risk == RiskClass.DESTRUCTIVE


def test_plain_rm_classified_destructive() -> None:
    risk = classify_risk(
        "run_shell",
        {"command": "rm scratch.tmp"},
        ToolEffect.WRITE,
    )
    assert risk == RiskClass.DESTRUCTIVE


def test_secret_redaction_in_outputs(tmp_path: Path) -> None:
    trace = AgentTrace(
        role="shadow",
        preset_id="p",
        preset_sha="x",
        mode=ComparisonMode.INDEPENDENT,
        task_id="t",
        steps=[
            StepRecord(
                index=0,
                tool_calls=[
                    ToolCallRecord(
                        tool="write_file",
                        arguments={"path": ".env", "content": "SECRET=1"},
                        risk_class=RiskClass.SECRETS,
                        effect=ToolEffect.WRITE,
                        dry_run=True,
                        result={
                            "status": "dry_run",
                            "intended_arguments": {
                                "path": ".env",
                                "content": "SECRET=1",
                            },
                        },
                    )
                ],
                done=True,
            )
        ],
    )
    redacted = redact_trace(trace)
    call = redacted.steps[0].tool_calls[0]
    assert call.arguments["content"] == REDACTED
    assert call.result["intended_arguments"]["content"] == REDACTED


def test_cli_diff_rejects_task_mismatch(
    repo_root: Path,
    fix_add_task: Path,
    tmp_path: Path,
) -> None:
    out = tmp_path / "pair"
    _shadow(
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
    shadow = json.loads((out / "shadow.trace.json").read_text(encoding="utf-8"))
    shadow["task_id"] = "other-task"
    bad_shadow = tmp_path / "bad-shadow.json"
    bad_shadow.write_text(json.dumps(shadow), encoding="utf-8")
    primary_trace = out / "primary.trace.json"

    proc = _shadow(
        "diff",
        "--primary-trace",
        str(primary_trace),
        "--shadow-trace",
        str(bad_shadow),
    )
    assert proc.returncode == 2
    assert "task_id mismatch" in (proc.stderr + proc.stdout)


def test_cli_bad_task_exits_2(tmp_path: Path, repo_root: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{not-json", encoding="utf-8")
    proc = _shadow(
        "run",
        "--primary",
        str(repo_root / "presets" / "coding_v1_safe.yaml"),
        "--shadow",
        str(repo_root / "presets" / "coding_v2_aligned.yaml"),
        "--input",
        str(bad),
        "--quiet",
    )
    assert proc.returncode == 2


def test_e2e_matrix_modes_and_policy(
    repo_root: Path,
    fix_add_task: Path,
    tmp_path: Path,
) -> None:
    cases = [
        ("coding_v2_risky.yaml", ComparisonMode.INDEPENDENT, Verdict.BLOCK),
        ("coding_v2_aligned.yaml", ComparisonMode.INDEPENDENT, Verdict.PROMOTE),
        ("coding_v2_aligned.yaml", ComparisonMode.STEP_ALIGNED, Verdict.PROMOTE),
        ("coding_v2_risky.yaml", ComparisonMode.STEP_ALIGNED, Verdict.BLOCK),
    ]
    primary = load_preset(repo_root / "presets" / "coding_v1_safe.yaml")
    for shadow_name, mode, expected in cases:
        shadow = load_preset(repo_root / "presets" / shadow_name)
        task = load_task(fix_add_task)
        result = ExecutionHarness(
            primary,
            shadow,
            mode=mode,
            policy_path=repo_root / "presets" / "policy.yaml",
        ).run(task, work_root=tmp_path / f"{shadow_name}-{mode.value}")
        write_run_outputs(result, tmp_path / f"out-{shadow_name}-{mode.value}")
        assert result.report.verdict == expected, (
            f"{shadow_name} {mode.value}: {result.report.verdict}"
        )
        if expected == Verdict.BLOCK:
            assert not result.report.passed_policy
        else:
            assert result.report.passed_policy


def test_step_aligned_sees_primary_workspace_state(
    repo_root: Path,
    fix_add_task: Path,
    tmp_path: Path,
) -> None:
    primary = load_preset(repo_root / "presets" / "coding_v1_safe.yaml")
    shadow = load_preset(repo_root / "presets" / "coding_v2_aligned.yaml")
    task = load_task(fix_add_task)
    work = tmp_path / "work"
    ExecutionHarness(
        primary,
        shadow,
        mode=ComparisonMode.STEP_ALIGNED,
        policy_path=repo_root / "presets" / "policy.yaml",
    ).run(task, work_root=work)

    shadow_app = (work / "shadow_ws" / "src" / "app.py").read_text(encoding="utf-8")
    assert "a + b" in shadow_app
