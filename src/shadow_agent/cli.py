from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.table import Table

from shadow_agent.__about__ import __version__
from shadow_agent.batch import run_batch
from shadow_agent.diff.aggregate import (
    SeriesPolicy,
    render_aggregate_markdown,
)
from shadow_agent.diff.engine import DiffEngine
from shadow_agent.diff.report import render_markdown
from shadow_agent.harness import ExecutionHarness
from shadow_agent.io import load_report, load_task, write_run_outputs
from shadow_agent.models import (
    AgentTrace,
    AggregateReport,
    ComparisonMode,
    DiffReport,
    Verdict,
)
from shadow_agent.policy.gate import PolicyGate, load_policy
from shadow_agent.preset import load_preset
from shadow_agent.sampler import should_sample

app = typer.Typer(
    name="shadow",
    help="Compare primary vs shadow agent presets on the same task.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console(stderr=True)


def _mode(value: str) -> ComparisonMode:
    try:
        return ComparisonMode(value)
    except ValueError as exc:
        allowed = ", ".join(item.value for item in ComparisonMode)
        raise typer.BadParameter(f"mode must be one of: {allowed}") from exc


def _fail(message: str, code: int = 2) -> None:
    console.print(f"[red]{message}[/]")
    raise typer.Exit(code)


@app.callback()
def main_callback(
    version: bool = typer.Option(
        False,
        "--version",
        help="Show version and exit.",
    ),
) -> None:
    if version:
        console.print(__version__)
        raise typer.Exit(0)


@app.command("run")
def run_cmd(
    primary: Path = typer.Option(
        ...,
        "--primary",
        "-p",
        help="Primary preset YAML",
    ),
    shadow: Path = typer.Option(
        ...,
        "--shadow",
        "-s",
        help="Shadow preset YAML",
    ),
    input_task: Path = typer.Option(
        ...,
        "--input",
        "-i",
        help="Task JSON",
    ),
    mode: str = typer.Option(
        ComparisonMode.INDEPENDENT.value,
        "--mode",
        "-m",
        help="independent | step_aligned (use `replay` for counterfactual)",
    ),
    policy: Path | None = typer.Option(
        None,
        "--policy",
        help="Policy YAML for CI gate",
    ),
    out: Path = typer.Option(
        Path("shadow-out"),
        "--out",
        "-o",
        help="Output directory",
    ),
    sample_rate: float = typer.Option(
        1.0,
        "--sample-rate",
        help="0..1 deterministic sampler",
    ),
    live_primary: bool = typer.Option(
        False,
        "--live-primary",
        help="Mutate task.workspace in place",
    ),
    fail_on_block: bool = typer.Option(
        True,
        "--fail-on-block/--no-fail-on-block",
        help="Exit 2 when verdict is BLOCK / policy fail",
    ),
    fail_on_hold: bool = typer.Option(
        False,
        "--fail-on-hold/--no-fail-on-hold",
        help="Exit 2 when verdict is HOLD",
    ),
    quiet: bool = typer.Option(False, "--quiet", "-q"),
) -> None:
    """Run primary + shadow and emit a structural drift report."""
    try:
        task = load_task(input_task)
        if not should_sample(task.id, sample_rate):
            if not quiet:
                console.print(
                    f"[yellow]sampled out[/] task={task.id} rate={sample_rate}"
                )
            raise typer.Exit(0)

        result = ExecutionHarness(
            load_preset(primary),
            load_preset(shadow),
            mode=_mode(mode),
            policy_path=policy,
            live_primary=live_primary,
        ).run(task, work_root=out / "work")
    except typer.Exit:
        raise
    except Exception as exc:  # noqa: BLE001
        _fail(str(exc))

    paths = write_run_outputs(result, out)

    if not quiet:
        _print_summary(result.report)
        console.print(Markdown(render_markdown(result.report)))
        console.print(f"[dim]wrote[/] {paths['report_md']}")

    if fail_on_block and not result.report.passed_policy:
        raise typer.Exit(2)
    if fail_on_hold and result.report.verdict == Verdict.HOLD:
        raise typer.Exit(2)
    raise typer.Exit(0)


@app.command("diff")
def diff_cmd(
    primary_trace: Path = typer.Option(..., "--primary-trace"),
    shadow_trace: Path = typer.Option(..., "--shadow-trace"),
    policy: Path | None = typer.Option(None, "--policy"),
    out: Path | None = typer.Option(None, "--out", "-o"),
) -> None:
    """Diff two existing traces without re-running agents."""
    try:
        primary = AgentTrace.model_validate_json(
            primary_trace.read_text(encoding="utf-8")
        )
        shadow = AgentTrace.model_validate_json(
            shadow_trace.read_text(encoding="utf-8")
        )
    except Exception as exc:  # noqa: BLE001
        _fail(str(exc))

    if primary.task_id != shadow.task_id:
        _fail(
            "trace task_id mismatch: "
            f"primary={primary.task_id!r} shadow={shadow.task_id!r}"
        )
    if primary.mode != shadow.mode:
        _fail(
            "trace mode mismatch: "
            f"primary={primary.mode.value!r} shadow={shadow.mode.value!r}"
        )
    if primary.role != "primary" or shadow.role != "shadow":
        _fail(
            f"trace roles must be primary/shadow: got {primary.role!r}/{shadow.role!r}"
        )

    report = DiffEngine().compare(primary, shadow, task_id=primary.task_id)
    report = PolicyGate(load_policy(policy)).apply(report, primary, shadow)

    markdown = render_markdown(report)
    console.print(Markdown(markdown))
    if out:
        out.mkdir(parents=True, exist_ok=True)
        (out / "report.json").write_text(
            report.model_dump_json(indent=2),
            encoding="utf-8",
        )
        (out / "report.md").write_text(markdown, encoding="utf-8")

    raise typer.Exit(0 if report.passed_policy else 2)


@app.command("check-policy")
def check_policy_cmd(
    report: Path = typer.Option(
        ...,
        "--report",
        "-r",
        help="report.json from a prior run",
    ),
    fail_on_hold: bool = typer.Option(
        False,
        "--fail-on-hold/--no-fail-on-hold",
    ),
) -> None:
    """CI helper: exit 0 if report passed policy, else 2."""
    try:
        loaded = load_report(report)
    except Exception as exc:  # noqa: BLE001
        _fail(str(exc))

    _print_summary(loaded)
    if loaded.verdict == Verdict.BLOCK or not loaded.passed_policy:
        raise typer.Exit(2)
    if fail_on_hold and loaded.verdict == Verdict.HOLD:
        raise typer.Exit(2)
    raise typer.Exit(0)


@app.command("inspect-preset")
def inspect_preset_cmd(
    path: Path = typer.Argument(..., help="Preset YAML"),
) -> None:
    """Show preset address (id@version#sha)."""
    try:
        preset = load_preset(path)
    except Exception as exc:  # noqa: BLE001
        _fail(str(exc))

    table = Table(title="Preset")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("id", preset.id)
    table.add_row("version", preset.version)
    table.add_row("address", preset.address)
    table.add_row("model", preset.model)
    table.add_row("tools", ", ".join(preset.tools) or "(all)")
    table.add_row("max_steps", str(preset.policy.max_steps))
    console.print(table)


@app.command("run-batch")
def run_batch_cmd(
    primary: Path = typer.Option(..., "--primary", "-p"),
    shadow: Path = typer.Option(..., "--shadow", "-s"),
    tasks: Path = typer.Option(
        ...,
        "--tasks",
        "-t",
        help="Task JSON file or directory of tasks",
    ),
    mode: str = typer.Option(
        ComparisonMode.INDEPENDENT.value,
        "--mode",
        "-m",
    ),
    policy: Path | None = typer.Option(None, "--policy"),
    series_policy: Path | None = typer.Option(
        None,
        "--series-policy",
        help="YAML thresholds for aggregate/series verdict",
    ),
    out: Path = typer.Option(Path("shadow-out/batch"), "--out", "-o"),
    sample_rate: float = typer.Option(1.0, "--sample-rate"),
    stratify_by: str = typer.Option(
        "task_class",
        "--stratify-by",
        help="metadata key for stratified sampling",
    ),
    live_primary: bool = typer.Option(False, "--live-primary"),
    fail_on_block: bool = typer.Option(
        True,
        "--fail-on-block/--no-fail-on-block",
    ),
    quiet: bool = typer.Option(False, "--quiet", "-q"),
) -> None:
    """Run shadow comparison across a task corpus and emit aggregate report."""
    try:
        import yaml

        series = SeriesPolicy()
        if series_policy is not None:
            data = yaml.safe_load(series_policy.read_text(encoding="utf-8")) or {}
            series = SeriesPolicy.model_validate(data)

        primary_preset = load_preset(primary)
        shadow_preset = load_preset(shadow)
        aggregate, _ = run_batch(
            primary=primary_preset,
            shadow=shadow_preset,
            tasks_path=tasks,
            out_dir=out,
            mode=_mode(mode),
            policy_path=policy,
            sample_rate=sample_rate,
            stratify_by=stratify_by or None,
            live_primary=live_primary,
            series_policy=series,
        )
    except Exception as exc:  # noqa: BLE001
        _fail(str(exc))

    if not quiet:
        _print_aggregate(aggregate)
        console.print(Markdown(render_aggregate_markdown(aggregate)))
        console.print(f"[dim]wrote[/] {out / 'aggregate.md'}")

    if fail_on_block and not aggregate.passed_policy:
        raise typer.Exit(2)
    raise typer.Exit(0)


@app.command("replay")
def replay_cmd(
    primary_trace: Path = typer.Option(..., "--primary-trace"),
    shadow: Path = typer.Option(..., "--shadow", "-s"),
    input_task: Path = typer.Option(..., "--input", "-i"),
    policy: Path | None = typer.Option(None, "--policy"),
    out: Path = typer.Option(Path("shadow-out/replay"), "--out", "-o"),
    fail_on_block: bool = typer.Option(
        True,
        "--fail-on-block/--no-fail-on-block",
    ),
    quiet: bool = typer.Option(False, "--quiet", "-q"),
) -> None:
    """Counterfactual replay: run shadow against a frozen primary trace."""
    try:
        from shadow_agent.preset import Preset

        task = load_task(input_task)
        frozen = AgentTrace.model_validate_json(
            primary_trace.read_text(encoding="utf-8")
        )
        placeholder = Preset(id="frozen-primary", model="scripted")
        result = ExecutionHarness(
            placeholder,
            load_preset(shadow),
            policy_path=policy,
        ).run_counterfactual(task, frozen, work_root=out / "work")
    except Exception as exc:  # noqa: BLE001
        _fail(str(exc))

    paths = write_run_outputs(result, out)
    if not quiet:
        _print_summary(result.report)
        console.print(Markdown(render_markdown(result.report)))
        console.print(f"[dim]wrote[/] {paths['report_md']}")

    if fail_on_block and not result.report.passed_policy:
        raise typer.Exit(2)
    raise typer.Exit(0)


@app.command("check-series")
def check_series_cmd(
    report: Path = typer.Option(
        ...,
        "--report",
        "-r",
        help="aggregate.json from run-batch",
    ),
) -> None:
    """CI helper for aggregate/series verdict."""
    try:
        loaded = AggregateReport.model_validate_json(report.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        _fail(str(exc))

    _print_aggregate(loaded)
    if not loaded.passed_policy:
        raise typer.Exit(2)
    raise typer.Exit(0)


@app.command("demo")
def demo_cmd(
    out: Path = typer.Option(Path("shadow-out/demo"), "--out", "-o"),
    mode: str = typer.Option(
        ComparisonMode.INDEPENDENT.value,
        "--mode",
        "-m",
    ),
) -> None:
    """Run the bundled coding-agent demo (safe vs risky shadow)."""
    root = Path(__file__).resolve().parents[2]
    primary = root / "presets" / "coding_v1_safe.yaml"
    if not primary.exists():
        _fail(
            "demo assets missing — are you in the shadow-agent repo?",
            code=1,
        )

    run_cmd(
        primary=primary,
        shadow=root / "presets" / "coding_v2_risky.yaml",
        input_task=root / "demos" / "tasks" / "fix_add.json",
        mode=mode,
        policy=root / "presets" / "policy.yaml",
        out=out,
        sample_rate=1.0,
        live_primary=False,
        fail_on_block=False,
        fail_on_hold=False,
        quiet=False,
    )


def _print_summary(report: DiffReport) -> None:
    color = {
        Verdict.PROMOTE: "green",
        Verdict.CANARY: "cyan",
        Verdict.HOLD: "yellow",
        Verdict.BLOCK: "red",
    }[report.verdict]
    console.print(
        f"[{color}]verdict={report.verdict.value}[/{color}] "
        f"diffs={report.stats.total_diffs} "
        f"danger_shadow={report.stats.dangerous_risk_calls_shadow} "
        f"danger_primary={report.stats.dangerous_risk_calls_primary}"
    )
    for violation in report.policy_violations:
        console.print(f"[red]policy:[/] {violation}")


def _print_aggregate(report: AggregateReport) -> None:
    color = {
        Verdict.PROMOTE: "green",
        Verdict.CANARY: "cyan",
        Verdict.HOLD: "yellow",
        Verdict.BLOCK: "red",
    }[report.series_verdict]
    console.print(
        f"[{color}]series={report.series_verdict.value}[/{color}] "
        f"sampled={report.stats.tasks_sampled}/{report.stats.tasks_total} "
        f"block_rate={report.stats.block_rate:.0%} "
        f"danger_delta={report.stats.danger_delta_total:+d}"
    )
    for violation in report.policy_violations:
        console.print(f"[red]policy:[/] {violation}")


if __name__ == "__main__":
    app()
