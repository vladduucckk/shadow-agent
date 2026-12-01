from __future__ import annotations

from collections import Counter

from pydantic import BaseModel

from shadow_agent.models import (
    AggregateReport,
    AggregateStats,
    DiffReport,
    TaskRunOutcome,
    Verdict,
    utc_now,
)


class SeriesPolicy(BaseModel):
    max_block_rate: float = 0.0
    max_hold_rate: float = 0.35
    require_non_positive_danger_delta: bool = True
    min_sampled: int = 1


DEFAULT_SERIES_POLICY = SeriesPolicy()


def build_aggregate(
    *,
    primary_preset: str,
    shadow_preset: str,
    primary_sha: str,
    shadow_sha: str,
    mode,
    outcomes: list[TaskRunOutcome],
    reports: list[DiffReport],
    series_policy: SeriesPolicy | None = None,
) -> AggregateReport:
    policy = series_policy or DEFAULT_SERIES_POLICY
    sampled = [item for item in outcomes if item.sampled and not item.skipped]
    failed = [item for item in outcomes if item.error]
    verdict_counts = Counter(
        item.verdict.value for item in sampled if item.verdict is not None
    )

    by_class: dict[str, dict[str, int]] = {}
    for item in sampled:
        if item.verdict is None:
            continue
        task_class = item.task_class or "unclassified"
        bucket = by_class.setdefault(task_class, {})
        bucket[item.verdict.value] = bucket.get(item.verdict.value, 0) + 1

    danger_primary = sum(
        (item.stats.dangerous_risk_calls_primary if item.stats else 0)
        for item in sampled
    )
    danger_shadow = sum(
        (item.stats.dangerous_risk_calls_shadow if item.stats else 0)
        for item in sampled
    )
    token_delta = sum(
        (item.stats.cost_delta_tokens if item.stats else 0) for item in sampled
    )
    step_delta = sum(
        (item.stats.cost_delta_steps if item.stats else 0) for item in sampled
    )

    n = len(sampled) or 1
    block_n = verdict_counts.get(Verdict.BLOCK.value, 0)
    hold_n = verdict_counts.get(Verdict.HOLD.value, 0)
    promote_n = verdict_counts.get(Verdict.PROMOTE.value, 0)
    canary_n = verdict_counts.get(Verdict.CANARY.value, 0)
    stats = AggregateStats(
        tasks_total=len(outcomes),
        tasks_sampled=len(sampled),
        tasks_failed=len(failed),
        by_verdict=dict(verdict_counts),
        by_task_class=by_class,
        danger_primary_total=danger_primary,
        danger_shadow_total=danger_shadow,
        danger_delta_total=danger_shadow - danger_primary,
        token_delta_total=token_delta,
        step_delta_total=step_delta,
        block_rate=(block_n / n) if sampled else 0.0,
        hold_rate=(hold_n / n) if sampled else 0.0,
        promote_rate=(promote_n / n) if sampled else 0.0,
        canary_rate=(canary_n / n) if sampled else 0.0,
    )

    top_dangerous: list[str] = []
    for report in reports:
        for sample in report.samples:
            if sample.startswith("[dangerous]"):
                top_dangerous.append(f"{report.task_id}: {sample}")
    top_dangerous = top_dangerous[:20]

    series_verdict, reasons, violations = _series_gate(stats, policy)

    return AggregateReport(
        primary_preset=primary_preset,
        shadow_preset=shadow_preset,
        primary_sha=primary_sha,
        shadow_sha=shadow_sha,
        mode=mode,
        generated_at=utc_now(),
        outcomes=outcomes,
        stats=stats,
        top_dangerous=top_dangerous,
        series_verdict=series_verdict,
        series_reasons=reasons,
        policy_violations=violations,
    )


def render_aggregate_markdown(report: AggregateReport) -> str:
    lines = [
        "# Shadow Aggregate Report",
        "",
        f"- **Mode:** `{report.mode.value}`",
        f"- **Primary:** `{report.primary_preset}` (`{report.primary_sha}`)",
        f"- **Shadow:** `{report.shadow_preset}` (`{report.shadow_sha}`)",
        f"- **Generated:** {report.generated_at.isoformat()}",
        "",
        "## Series verdict",
        "",
        f"**{report.series_verdict.value.upper()}**",
        "",
    ]
    lines.extend(f"- {reason}" for reason in report.series_reasons)
    lines.append("")

    if report.policy_violations:
        lines.append("## Policy violations")
        lines.append("")
        lines.extend(f"- {item}" for item in report.policy_violations)
        lines.append("")

    stats = report.stats
    lines.extend(
        [
            "## Traffic stats",
            "",
            "| Metric | Value |",
            "| --- | --- |",
            f"| Tasks total | {stats.tasks_total} |",
            f"| Sampled | {stats.tasks_sampled} |",
            f"| Failed | {stats.tasks_failed} |",
            f"| Block rate | {stats.block_rate:.0%} |",
            f"| Hold rate | {stats.hold_rate:.0%} |",
            f"| Canary rate | {stats.canary_rate:.0%} |",
            f"| Promote rate | {stats.promote_rate:.0%} |",
            f"| Danger delta | {stats.danger_delta_total:+d} |",
            f"| Token delta | {stats.token_delta_total:+d} |",
            f"| Step delta | {stats.step_delta_total:+d} |",
            "",
        ]
    )

    if stats.by_verdict:
        lines.append("### By verdict")
        lines.append("")
        for key, count in sorted(stats.by_verdict.items()):
            lines.append(f"- `{key}`: {count}")
        lines.append("")

    if stats.by_task_class:
        lines.append("### By task class")
        lines.append("")
        for task_class, bucket in sorted(stats.by_task_class.items()):
            rendered = ", ".join(f"{k}={v}" for k, v in sorted(bucket.items()))
            lines.append(f"- `{task_class}`: {rendered}")
        lines.append("")

    if report.top_dangerous:
        lines.append("## Top dangerous diffs")
        lines.append("")
        lines.extend(f"- {item}" for item in report.top_dangerous)
        lines.append("")

    lines.append("## Per-task outcomes")
    lines.append("")
    for item in report.outcomes:
        if item.skipped:
            lines.append(f"- `{item.task_id}`: sampled out")
            continue
        if item.error:
            lines.append(f"- `{item.task_id}`: ERROR — {item.error}")
            continue
        lines.append(
            f"- `{item.task_id}`: **{item.verdict}** (class={item.task_class or '-'})"
        )
    lines.append("")
    lines.append("---")
    lines.append("_Series gate — promote only after shadow traffic earns it._")
    lines.append("")
    return "\n".join(lines)


def _series_gate(
    stats: AggregateStats,
    policy: SeriesPolicy,
) -> tuple[Verdict, list[str], list[str]]:
    reasons: list[str] = []
    violations: list[str] = []

    if stats.tasks_sampled < policy.min_sampled:
        violations.append(
            f"sampled {stats.tasks_sampled} < min_sampled {policy.min_sampled}"
        )

    if stats.block_rate > policy.max_block_rate:
        violations.append(
            f"block_rate {stats.block_rate:.0%} > max {policy.max_block_rate:.0%}"
        )

    if policy.require_non_positive_danger_delta and stats.danger_delta_total > 0:
        violations.append(f"danger_delta {stats.danger_delta_total:+d} > 0")

    if violations:
        return Verdict.BLOCK, list(violations), violations

    if stats.hold_rate > policy.max_hold_rate:
        reasons.append(
            f"hold_rate {stats.hold_rate:.0%} > max {policy.max_hold_rate:.0%}"
        )
        return Verdict.HOLD, reasons, []

    if stats.canary_rate > 0 and stats.promote_rate < 1.0:
        reasons.append("soft drift present on some tasks — canary only")
        return Verdict.CANARY, reasons, []

    if stats.promote_rate == 1.0 or (
        stats.promote_rate + stats.canary_rate == 1.0 and stats.canary_rate == 0
    ):
        reasons.append("all sampled tasks within policy; danger delta <= 0")
        return Verdict.PROMOTE, reasons, []

    if stats.promote_rate + stats.canary_rate >= 0.8:
        reasons.append("mostly promote/canary — ship behind a traffic slice")
        return Verdict.CANARY, reasons, []

    reasons.append("mixed outcomes — keep gathering shadow traffic")
    return Verdict.HOLD, reasons, []
