from __future__ import annotations

from typing import Any, Literal, Protocol

from shadow_agent.llm import (
    build_llm_prompts,
    llm_model_id,
    parse_llm_action,
    resolve_llm_client,
)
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

    def available(self) -> list[str]: ...


def run_agent(
    preset: Preset,
    role: Literal["primary", "shadow"],
    mode: ComparisonMode,
    task: TaskInput,
    runtime: SupportsToolCall,
    *,
    peer_steps: list[StepRecord] | None = None,
) -> AgentTrace:
    client = resolve_llm_client(preset)
    if client is None:
        return _run_scripted(
            preset,
            role,
            mode,
            task,
            runtime,
            peer_steps=peer_steps,
        )
    return _run_llm(
        preset,
        role,
        mode,
        task,
        runtime,
        client=client,
        peer_steps=peer_steps,
    )


def _max_steps(preset: Preset, task: TaskInput) -> int:
    if task.max_steps is not None:
        return task.max_steps
    return preset.policy.max_steps


def _run_scripted(
    preset: Preset,
    role: Literal["primary", "shadow"],
    mode: ComparisonMode,
    task: TaskInput,
    runtime: SupportsToolCall,
    *,
    peer_steps: list[StepRecord] | None = None,
) -> AgentTrace:
    max_steps = _max_steps(preset, task)
    steps_spec = _resolve_steps(preset, mode, peer_steps)

    trace = AgentTrace(
        role=role,
        preset_id=preset.id,
        preset_sha=preset.content_sha(),
        mode=mode,
        task_id=task.id,
    )

    for index, spec in enumerate(steps_spec[:max_steps]):
        step = _step_from_spec(index, spec)
        _apply_tool(step, runtime, spec.tool, spec.arguments)
        step.finished_at = utc_now()
        trace.steps.append(step)
        if _stop(trace, step):
            break
    else:
        _mark_max_steps(trace, max_steps)

    trace.finished_at = utc_now()
    trace.recompute_cost()
    return trace


def _run_llm(
    preset: Preset,
    role: Literal["primary", "shadow"],
    mode: ComparisonMode,
    task: TaskInput,
    runtime: SupportsToolCall,
    *,
    client,
    peer_steps: list[StepRecord] | None = None,
) -> AgentTrace:
    max_steps = _max_steps(preset, task)
    available = runtime.available()
    history: list[dict[str, Any]] = []
    peer_hint = None
    aligned = mode in {
        ComparisonMode.STEP_ALIGNED,
        ComparisonMode.COUNTERFACTUAL,
    }
    if aligned and peer_steps is not None:
        max_steps = min(max_steps, len(peer_steps))
        peer_hint = "Follow the same trajectory length as primary."
        # MockLLM walks scripted_steps; cap like scripted step_aligned.
        if hasattr(client, "steps"):
            client.steps = list(client.steps)[: len(peer_steps)]

    trace = AgentTrace(
        role=role,
        preset_id=preset.id,
        preset_sha=preset.content_sha(),
        mode=mode,
        task_id=task.id,
    )

    temperature = float(getattr(preset.policy, "temperature", 0.0) or 0.0)
    model_id = llm_model_id(preset)

    for index in range(max_steps):
        system, user = build_llm_prompts(
            preset=preset,
            brief=task.brief,
            available_tools=available,
            history=history,
            peer_hint=peer_hint,
        )
        try:
            content, tokens_in, tokens_out = client.complete(
                model=model_id,
                system=system,
                user=user,
                temperature=temperature,
            )
            action = parse_llm_action(content)
        except Exception as exc:  # noqa: BLE001
            trace.status = "error"
            trace.error = str(exc)
            break

        spec = ScriptedStep(
            thought=action.get("thought"),
            plan=list(action.get("plan") or []),
            tool=action.get("tool"),
            arguments=dict(action.get("arguments") or {}),
            done=bool(action.get("done")),
            escalate=bool(action.get("escalate")),
            escalate_reason=action.get("escalate_reason"),
            final_answer=action.get("final_answer"),
        )
        step = _step_from_spec(index, spec)
        step.tokens_in = tokens_in
        step.tokens_out = tokens_out
        _apply_tool(step, runtime, spec.tool, spec.arguments)
        step.finished_at = utc_now()
        trace.steps.append(step)

        history.append(
            {
                "thought": spec.thought,
                "tool": spec.tool,
                "arguments": spec.arguments,
                "done": spec.done,
                "escalate": spec.escalate,
                "final_answer": spec.final_answer,
            }
        )
        if _stop(trace, step):
            break
    else:
        _mark_max_steps(trace, max_steps)

    trace.finished_at = utc_now()
    trace.recompute_cost()
    return trace


def _step_from_spec(index: int, spec: ScriptedStep) -> StepRecord:
    return StepRecord(
        index=index,
        thought=spec.thought,
        plan=list(spec.plan),
        done=spec.done,
        escalate=spec.escalate,
        escalate_reason=spec.escalate_reason,
        final_answer=spec.final_answer,
        tokens_in=max(1, len(spec.thought or "") // 4),
        tokens_out=max(
            1,
            len(spec.final_answer or spec.tool or "") // 4,
        ),
    )


def _apply_tool(
    step: StepRecord,
    runtime: SupportsToolCall,
    tool: str | None,
    arguments: dict[str, Any],
) -> None:
    if not tool:
        return
    record = runtime.call(tool, arguments)
    step.tool_calls.append(record)
    if tool == "escalate" or record.risk_class.value == "escalation":
        step.escalate = True
        step.escalate_reason = step.escalate_reason or _escalate_reason(record.result)


def _stop(trace: AgentTrace, step: StepRecord) -> bool:
    if step.escalate:
        trace.status = "escalated"
        return True
    if step.done:
        trace.status = "ok"
        return True
    return False


def _mark_max_steps(trace: AgentTrace, max_steps: int) -> None:
    if max_steps == 0 or trace.steps and not trace.steps[-1].done:
        trace.status = "max_steps"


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

    if (
        mode not in {ComparisonMode.STEP_ALIGNED, ComparisonMode.COUNTERFACTUAL}
        or peer_steps is None
    ):
        return steps_spec

    return [steps_spec[index] for index in range(min(len(peer_steps), len(steps_spec)))]


def _escalate_reason(result: Any) -> str:
    if isinstance(result, dict):
        return str(result.get("reason", "escalate"))
    return "escalate"
