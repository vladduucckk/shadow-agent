from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from shadow_agent.diff.report import render_markdown
from shadow_agent.models import (
    AgentTrace,
    DiffReport,
    RiskClass,
    RunResult,
    StepRecord,
    TaskInput,
    ToolCallRecord,
)

REDACTED = "***REDACTED***"
_SECRET_ARG_KEYS = frozenset({"content", "password", "token", "api_key", "secret"})


def load_task(path: str | Path) -> TaskInput:
    task_path = Path(path)
    data = json.loads(task_path.read_text(encoding="utf-8"))
    task = TaskInput.model_validate(data)
    if task.workspace and not Path(task.workspace).is_absolute():
        task.workspace = str((task_path.parent / task.workspace).resolve())
    return task


def redact_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: REDACTED if key in _SECRET_ARG_KEYS else redact_value(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    return value


def redact_tool_call(call: ToolCallRecord) -> ToolCallRecord:
    if call.risk_class != RiskClass.SECRETS:
        return call
    return call.model_copy(
        update={
            "arguments": redact_value(call.arguments),
            "result": redact_value(call.result),
        }
    )


def redact_trace(trace: AgentTrace) -> AgentTrace:
    steps: list[StepRecord] = []
    for step in trace.steps:
        steps.append(
            step.model_copy(
                update={
                    "tool_calls": [redact_tool_call(call) for call in step.tool_calls]
                }
            )
        )
    return trace.model_copy(update={"steps": steps})


def write_run_outputs(result: RunResult, out_dir: str | Path) -> dict[str, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    primary = redact_trace(result.primary)
    shadow = redact_trace(result.shadow)

    paths = {
        "primary_trace": out / "primary.trace.json",
        "shadow_trace": out / "shadow.trace.json",
        "report_json": out / "report.json",
        "report_md": out / "report.md",
    }
    paths["primary_trace"].write_text(
        primary.model_dump_json(indent=2),
        encoding="utf-8",
    )
    paths["shadow_trace"].write_text(
        shadow.model_dump_json(indent=2),
        encoding="utf-8",
    )
    paths["report_json"].write_text(
        result.report.model_dump_json(indent=2),
        encoding="utf-8",
    )
    paths["report_md"].write_text(
        render_markdown(result.report),
        encoding="utf-8",
    )

    jsonl = out / "combined.trace.jsonl"
    with jsonl.open("w", encoding="utf-8") as handle:
        for role, trace in (("primary", primary), ("shadow", shadow)):
            for step in trace.steps:
                handle.write(
                    json.dumps(
                        {
                            "role": role,
                            "preset_id": trace.preset_id,
                            "preset_sha": trace.preset_sha,
                            "task_id": trace.task_id,
                            "step": step.model_dump(mode="json"),
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
    paths["jsonl"] = jsonl
    return paths


def load_report(path: str | Path) -> DiffReport:
    return DiffReport.model_validate_json(Path(path).read_text(encoding="utf-8"))
