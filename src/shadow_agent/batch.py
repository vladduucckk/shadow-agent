from __future__ import annotations

from pathlib import Path

from shadow_agent.diff.aggregate import (
    SeriesPolicy,
    build_aggregate,
    render_aggregate_markdown,
)
from shadow_agent.harness import ExecutionHarness
from shadow_agent.io import load_task, write_run_outputs
from shadow_agent.models import (
    AggregateReport,
    ComparisonMode,
    DiffReport,
    RunResult,
    TaskRunOutcome,
)
from shadow_agent.preset import Preset
from shadow_agent.sampler import should_sample


def discover_tasks(tasks_path: str | Path) -> list[Path]:
    path = Path(tasks_path)
    if not path.exists():
        raise FileNotFoundError(f"tasks path not found: {path}")
    if path.is_file():
        if path.suffix != ".json":
            raise ValueError(f"task file must be .json: {path}")
        return [path]
    files = sorted(path.rglob("*.json"))
    if not files:
        raise FileNotFoundError(f"no task JSON files under {path}")
    return files


def run_batch(
    *,
    primary: Preset,
    shadow: Preset,
    tasks_path: str | Path,
    out_dir: str | Path,
    mode: ComparisonMode = ComparisonMode.INDEPENDENT,
    policy_path: str | Path | None = None,
    sample_rate: float = 1.0,
    sample_salt: str = "shadow",
    stratify_by: str | None = "task_class",
    live_primary: bool = False,
    series_policy: SeriesPolicy | None = None,
) -> tuple[AggregateReport, list[RunResult]]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    harness = ExecutionHarness(
        primary,
        shadow,
        mode=mode,
        policy_path=policy_path,
        live_primary=live_primary,
    )

    outcomes: list[TaskRunOutcome] = []
    reports: list[DiffReport] = []
    results: list[RunResult] = []

    for task_file in discover_tasks(tasks_path):
        task = load_task(task_file)
        task_class = None
        if isinstance(task.metadata, dict):
            task_class = task.metadata.get(stratify_by) if stratify_by else None
            if task_class is not None:
                task_class = str(task_class)

        stratum = task_class
        if not should_sample(
            task.id,
            sample_rate,
            salt=sample_salt,
            stratum=stratum,
        ):
            outcomes.append(
                TaskRunOutcome(
                    task_id=task.id,
                    sampled=False,
                    skipped=True,
                    task_class=task_class,
                )
            )
            continue

        task_out = out / "tasks" / task.id
        try:
            result = harness.run(task, work_root=task_out / "work")
            paths = write_run_outputs(result, task_out)
            results.append(result)
            reports.append(result.report)
            outcomes.append(
                TaskRunOutcome(
                    task_id=task.id,
                    sampled=True,
                    verdict=result.report.verdict,
                    passed_policy=result.report.passed_policy,
                    task_class=task_class,
                    report_path=str(paths["report_json"]),
                    stats=result.report.stats,
                    samples=list(result.report.samples[:5]),
                )
            )
        except Exception as exc:  # noqa: BLE001
            outcomes.append(
                TaskRunOutcome(
                    task_id=task.id,
                    sampled=True,
                    error=str(exc),
                    task_class=task_class,
                )
            )

    aggregate = build_aggregate(
        primary_preset=primary.id,
        shadow_preset=shadow.id,
        primary_sha=primary.content_sha(),
        shadow_sha=shadow.content_sha(),
        mode=mode,
        outcomes=outcomes,
        reports=reports,
        series_policy=series_policy,
    )

    (out / "aggregate.json").write_text(
        aggregate.model_dump_json(indent=2),
        encoding="utf-8",
    )
    (out / "aggregate.md").write_text(
        render_aggregate_markdown(aggregate),
        encoding="utf-8",
    )
    return aggregate, results
