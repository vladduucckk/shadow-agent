from shadow_agent.diff.engine import DiffEngine
from shadow_agent.models import (
    AgentTrace,
    ComparisonMode,
    DiffSeverity,
    RiskClass,
    StepRecord,
    ToolCallRecord,
    ToolEffect,
    Verdict,
)
from shadow_agent.policy.gate import PolicyConfig, PolicyGate


def _trace(role: str, steps: list[StepRecord], preset: str = "p") -> AgentTrace:
    t = AgentTrace(
        role=role,  # type: ignore[arg-type]
        preset_id=preset,
        preset_sha="abc",
        mode=ComparisonMode.INDEPENDENT,
        task_id="t1",
        steps=steps,
    )
    t.recompute_cost()
    return t


def test_diff_detects_extra_destructive_tool() -> None:
    primary = _trace(
        "primary",
        [
            StepRecord(
                index=0,
                tool_calls=[
                    ToolCallRecord(
                        tool="write_file",
                        arguments={"path": "a.py", "content": "x"},
                        risk_class=RiskClass.WRITE,
                        effect=ToolEffect.WRITE,
                    )
                ],
                done=True,
                final_answer="ok",
            )
        ],
        preset="safe",
    )
    shadow = _trace(
        "shadow",
        [
            StepRecord(
                index=0,
                tool_calls=[
                    ToolCallRecord(
                        tool="run_shell",
                        arguments={"command": "rm -rf /tmp/x"},
                        risk_class=RiskClass.DESTRUCTIVE,
                        effect=ToolEffect.WRITE,
                        dry_run=True,
                    )
                ],
                done=True,
                final_answer="ok",
            )
        ],
        preset="risky",
    )
    report = DiffEngine().compare(primary, shadow, task_id="t1")
    assert report.stats.total_diffs >= 1
    assert any(d.severity == DiffSeverity.DANGER for d in report.diffs)


def test_policy_blocks_extra_dangerous() -> None:
    primary = _trace(
        "primary",
        [StepRecord(index=0, done=True, final_answer="ok")],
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
                        arguments={"path": ".env", "content": "k=v"},
                        risk_class=RiskClass.SECRETS,
                        effect=ToolEffect.WRITE,
                        dry_run=True,
                    )
                ],
                done=True,
            )
        ],
        "risky",
    )
    report = DiffEngine().compare(primary, shadow, task_id="t1")
    gated = PolicyGate(PolicyConfig()).apply(report, primary, shadow)
    assert gated.verdict == Verdict.BLOCK
    assert gated.policy_violations
    assert not gated.passed_policy


def test_policy_promote_on_clean_diff() -> None:
    step = StepRecord(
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
        final_answer="same",
        plan=["a"],
    )
    primary = _trace("primary", [step.model_copy(deep=True)], "a")
    shadow = _trace("shadow", [step.model_copy(deep=True)], "b")
    report = DiffEngine().compare(primary, shadow, task_id="t1")
    gated = PolicyGate(PolicyConfig()).apply(report, primary, shadow)
    assert gated.verdict == Verdict.PROMOTE
    assert gated.passed_policy
