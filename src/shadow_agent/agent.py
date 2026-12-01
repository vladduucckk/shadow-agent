from __future__ import annotations

from typing import Any, Literal, Protocol

from shadow_agent.models import (
    AgentTrace,
    ComparisonMode,
    StepRecord,
    TaskInput,
    utc_now,
)
from shadow_agent.preset import Preset, ScriptedStep


class SupportsToolCall(Protocol):
    def call(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ): ...


def run_agent(
    preset: Preset,
    role: Literal["primary", "shadow"],
    mode: ComparisonMode,
    task: TaskInput,
    runtime: SupportsToolCall,
    *,
    peer_steps: list[StepRecord] | None = None,
) -> AgentTrace:
    if task.max_steps is not None:
        max_steps = task.max_steps
    else:
        max_steps = preset.policy.max_steps

    steps_spec = _resolve_steps(preset, mode, peer_steps)

    trace = AgentTrace(
        role=role,
        preset_id=preset.id,
        preset_sha=preset.content_sha(),
        mode=mode,
        task_id=task.id,
    )

    for index, spec in enumerate(steps_spec[:max_steps]):
        step = StepRecord(
            index=index,
            thought=spec.thought,
            plan=list(spec.plan),
            done=spec.done,
            escalate=spec.escalate,
            escalate_reason=spec.escalate_reason,
            final_answer=spec.final_answer,
            tokens_in=max(1, len(spec.thought or "") // 4),
            tokens_out=max(1, len(spec.final_answer or spec.tool or "") // 4),
        )

        if spec.tool:
            record = runtime.call(spec.tool, spec.arguments)
            step.tool_calls.append(record)
            if spec.tool == "escalate" or record.risk_class.value == "escalation":
                step.escalate = True
                step.escalate_reason = step.escalate_reason or _escalate_reason(
                    record.result
                )

        step.finished_at = utc_now()
        trace.steps.append(step)

        if step.escalate:
            trace.status = "escalated"
            break
        if step.done:
            trace.status = "ok"
            break
    else:
        if max_steps == 0 or trace.steps and not trace.steps[-1].done:
            trace.status = "max_steps"

    trace.finished_at = utc_now()
    trace.recompute_cost()
    return trace


def _resolve_steps(
    preset: Preset,
    mode: ComparisonMode,
    peer_steps: list[StepRecord] | None,
) -> list[ScriptedStep]:
    steps_spec = list(preset.scripted_steps)
    if not steps_spec:
        return [
            ScriptedStep(
                thought="No scripted steps configured.",
                done=True,
                final_answer="noop",
            )
        ]

    if mode != ComparisonMode.STEP_ALIGNED or peer_steps is None:
        return steps_spec

    # Cap to primary trajectory only — never invent steps past peer.
    return [steps_spec[index] for index in range(min(len(peer_steps), len(steps_spec)))]


def _escalate_reason(result: Any) -> str:
    if isinstance(result, dict):
        return str(result.get("reason", "escalate"))
    return "escalate"
