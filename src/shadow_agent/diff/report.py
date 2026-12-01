from __future__ import annotations

from shadow_agent.models import DiffReport, Verdict

VERDICT_LABEL = {
    Verdict.PROMOTE: "PROMOTE — safe to advance shadow toward primary",
    Verdict.CANARY: "CANARY — ship to a traffic slice only",
    Verdict.HOLD: "HOLD — keep gathering shadow traffic",
    Verdict.BLOCK: "BLOCK — do not promote; policy/risk regressions",
}


def render_markdown(report: DiffReport) -> str:
    lines: list[str] = [
        f"# Shadow Diff Report — `{report.task_id}`",
        "",
        f"- **Mode:** `{report.mode.value}`",
        (f"- **Primary:** `{report.primary_preset}` (`{report.primary_sha}`)"),
        (f"- **Shadow:** `{report.shadow_preset}` (`{report.shadow_sha}`)"),
        f"- **Generated:** {report.generated_at.isoformat()}",
        "",
        "## Verdict",
        "",
        f"**{VERDICT_LABEL[report.verdict]}**",
        "",
    ]

    if report.verdict_reasons:
        lines.extend(f"- {reason}" for reason in report.verdict_reasons)
        lines.append("")

    if report.policy_violations:
        lines.append("## Policy violations")
        lines.append("")
        lines.extend(f"- {item}" for item in report.policy_violations)
        lines.append("")

    stats = report.stats
    lines.extend(
        [
            "## Drift stats",
            "",
            "| Metric | Value |",
            "| --- | --- |",
            f"| Total diffs | {stats.total_diffs} |",
            (f"| Dangerous calls (primary) | {stats.dangerous_risk_calls_primary} |"),
            (f"| Dangerous calls (shadow) | {stats.dangerous_risk_calls_shadow} |"),
            f"| Token delta | {stats.cost_delta_tokens:+d} |",
            f"| Step delta | {stats.cost_delta_steps:+d} |",
            f"| Tool-call delta | {stats.cost_delta_tool_calls:+d} |",
            f"| Shadow done earlier | {stats.shadow_done_earlier} |",
            f"| Shadow escalates more | {stats.shadow_escalates_more} |",
            "",
        ]
    )

    if stats.by_kind:
        lines.append("### By kind")
        lines.append("")
        for key, count in sorted(
            stats.by_kind.items(),
            key=lambda item: (-item[1], item[0]),
        ):
            lines.append(f"- `{key}`: {count}")
        lines.append("")

    if stats.by_severity:
        lines.append("### By severity")
        lines.append("")
        for key, count in sorted(
            stats.by_severity.items(),
            key=lambda item: (-item[1], item[0]),
        ):
            lines.append(f"- `{key}`: {count}")
        lines.append("")

    if report.samples:
        lines.append("## Samples")
        lines.append("")
        lines.extend(f"- {sample}" for sample in report.samples)
        lines.append("")

    if report.diffs:
        lines.append("## All diffs")
        lines.append("")
        for item in report.diffs:
            risk = f" risk=`{item.risk_class.value}`" if item.risk_class else ""
            step = f" step={item.step_index}" if item.step_index is not None else ""
            lines.append(
                f"- **{item.severity.value.upper()}** "
                f"`{item.kind.value}`{step}{risk}: {item.summary}"
            )
        lines.append("")

    lines.extend(
        [
            "---",
            "_Shadow Agent — behavioral drift, not beauty contest._",
            "",
        ]
    )
    return "\n".join(lines)
