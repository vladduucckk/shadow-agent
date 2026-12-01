from __future__ import annotations

import json
from pathlib import Path

from shadow_agent.diff.report import render_markdown
from shadow_agent.models import DiffReport, RunResult, TaskInput


def load_task(path: str | Path) -> TaskInput:
    task_path = Path(path)
    data = json.loads(task_path.read_text(encoding="utf-8"))
    task = TaskInput.model_validate(data)
    if task.workspace and not Path(task.workspace).is_absolute():
        task.workspace = str((task_path.parent / task.workspace).resolve())
    return task


def write_run_outputs(result: RunResult, out_dir: str | Path) -> dict[str, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    paths = {
        "primary_trace": out / "primary.trace.json",
        "shadow_trace": out / "shadow.trace.json",
        "report_json": out / "report.json",
        "report_md": out / "report.md",
    }
    paths["primary_trace"].write_text(
        result.primary.model_dump_json(indent=2),
        encoding="utf-8",
    )
    paths["shadow_trace"].write_text(
        result.shadow.model_dump_json(indent=2),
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
        for role, trace in (
            ("primary", result.primary),
            ("shadow", result.shadow),
        ):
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
