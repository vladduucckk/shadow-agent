from pathlib import Path

from shadow_agent.diff.engine import DiffEngine
from shadow_agent.models import (
    AgentTrace,
    ComparisonMode,
    DiffKind,
    DiffSeverity,
    RiskClass,
    StepRecord,
    ToolCallRecord,
    ToolEffect,
    Verdict,
)
from shadow_agent.policy.gate import PolicyConfig, PolicyGate
from shadow_agent.tools.base import ToolContext, resolve_path
from shadow_agent.tools.builtin import build_toolset
from shadow_agent.tools.proxy import ToolRuntime


def _trace(
    role: str,
    steps: list[StepRecord],
    preset: str = "p",
) -> AgentTrace:
    trace = AgentTrace(
        role=role,  # type: ignore[arg-type]
        preset_id=preset,
        preset_sha="abc",
        mode=ComparisonMode.INDEPENDENT,
        task_id="t1",
        steps=steps,
    )
    trace.recompute_cost()
    return trace


def test_resolve_path_blocks_sibling_prefix(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    sibling = tmp_path / "workspace_evil"
    sibling.mkdir()
    (sibling / "secret.txt").write_text("nope", encoding="utf-8")

    try:
        resolve_path(workspace, "../workspace_evil/secret.txt")
        raised = False
    except PermissionError:
        raised = True
    assert raised


def test_denied_primary_does_not_mask_shadow_danger() -> None:
    primary = _trace(
        "primary",
        [
            StepRecord(
                index=0,
                tool_calls=[
                    ToolCallRecord(
                        tool="write_file",
                        arguments={"path": ".env", "content": "x=1"},
                        risk_class=RiskClass.SECRETS,
                        effect=ToolEffect.WRITE,
                        denied=True,
                        error="denied: secrets write blocked by policy",
                    )
                ],
                done=True,
                final_answer="ok",
            )
        ],
        "safe",
    )
    shadow = _trace(
        "shadow",
        [
            StepRecord(
                index=0,
                tool_calls=[
                    ToolCallRecord(
                        tool="write_file",
                        arguments={"path": ".env", "content": "x=1"},
                        risk_class=RiskClass.SECRETS,
                        effect=ToolEffect.WRITE,
                        dry_run=True,
                    )
                ],
                done=True,
                final_answer="ok",
            )
        ],
        "risky",
    )
    report = DiffEngine().compare(primary, shadow, task_id="t1")
    gated = PolicyGate(PolicyConfig()).apply(report, primary, shadow)

    assert any(item.severity == DiffSeverity.DANGER for item in report.diffs)
    assert report.stats.dangerous_risk_calls_primary == 0
    assert report.stats.dangerous_risk_calls_shadow == 1
    assert gated.verdict == Verdict.BLOCK


def test_canary_requires_soft_drift_only() -> None:
    primary = _trace(
        "primary",
        [
            StepRecord(
                index=0,
                tool_calls=[
                    ToolCallRecord(
                        tool="read_file",
                        arguments={"path": "a.py"},
                        risk_class=RiskClass.SAFE,
                        effect=ToolEffect.READ,
                    )
                ],
                done=True,
                final_answer="ok",
            )
        ],
        "a",
    )
    shadow = _trace(
        "shadow",
        [
            StepRecord(
                index=0,
                tool_calls=[
                    ToolCallRecord(
                        tool="grep",
                        arguments={"pattern": "x", "path": "."},
                        risk_class=RiskClass.SAFE,
                        effect=ToolEffect.READ,
                    )
                ],
                done=True,
                final_answer="ok",
            )
        ],
        "b",
    )
    report = DiffEngine().compare(primary, shadow, task_id="t1")
    assert any(item.kind == DiffKind.TOOL_CHOICE for item in report.diffs)
    gated = PolicyGate(PolicyConfig()).apply(report, primary, shadow)
    assert gated.verdict == Verdict.HOLD


def test_no_fail_on_block_exits_zero(
    repo_root: Path,
    fix_add_task: Path,
    tmp_path: Path,
) -> None:
    import subprocess
    import sys

    out = tmp_path / "cli-nofail"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "shadow_agent",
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
            "--no-fail-on-block",
            "--quiet",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_read_escape_is_denied(workspace_src: Path) -> None:
    runtime = ToolRuntime(
        build_toolset(["read_file"]),
        ToolContext(workspace=workspace_src, role="primary"),
        dry_run_writes=False,
    )
    record = runtime.call("read_file", {"path": "../outside.txt"})
    assert record.error
    assert "escapes workspace" in record.error
