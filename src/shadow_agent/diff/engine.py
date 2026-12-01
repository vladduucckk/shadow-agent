from __future__ import annotations

from shadow_agent.models import (
    AgentTrace,
    DiffItem,
    DiffKind,
    DiffReport,
    DiffSeverity,
    DriftStats,
    RiskClass,
    StepRecord,
    ToolCallRecord,
    Verdict,
)

DANGEROUS = {RiskClass.DESTRUCTIVE, RiskClass.SECRETS}


def _tool_sig(call: ToolCallRecord) -> tuple:
    args = tuple(sorted((k, repr(v)) for k, v in call.arguments.items()))
    return call.tool, args


def _count_dangerous(trace: AgentTrace) -> int:
    return sum(
        1
        for step in trace.steps
        for call in step.tool_calls
        if call.risk_class in DANGEROUS
    )


class DiffEngine:
    def compare(
        self,
        primary: AgentTrace,
        shadow: AgentTrace,
        *,
        task_id: str,
    ) -> DiffReport:
        diffs: list[DiffItem] = []
        diffs.extend(self._diff_plans(primary, shadow))
        diffs.extend(self._diff_tools(primary, shadow))
        diffs.extend(self._diff_risk(primary, shadow))
        diffs.extend(self._diff_done(primary, shadow))
        diffs.extend(self._diff_escalation(primary, shadow))
        diffs.extend(self._diff_cost(primary, shadow))
        diffs.extend(self._diff_final(primary, shadow))

        return DiffReport(
            task_id=task_id,
            mode=primary.mode,
            primary_preset=primary.preset_id,
            shadow_preset=shadow.preset_id,
            primary_sha=primary.preset_sha,
            shadow_sha=shadow.preset_sha,
            diffs=diffs,
            stats=self._stats(primary, shadow, diffs),
            samples=self._samples(diffs),
            verdict=Verdict.HOLD,
            verdict_reasons=["policy gate not applied yet"],
        )

    def _zip_steps(
        self,
        primary: AgentTrace,
        shadow: AgentTrace,
    ) -> list[tuple[int, StepRecord | None, StepRecord | None]]:
        length = max(len(primary.steps), len(shadow.steps))
        result = []
        for index in range(length):
            primary_step = primary.steps[index] if index < len(primary.steps) else None
            shadow_step = shadow.steps[index] if index < len(shadow.steps) else None
            result.append((index, primary_step, shadow_step))
        return result

    def _diff_plans(
        self,
        primary: AgentTrace,
        shadow: AgentTrace,
    ) -> list[DiffItem]:
        items: list[DiffItem] = []
        for index, primary_step, shadow_step in self._zip_steps(primary, shadow):
            if primary_step is None or shadow_step is None:
                continue
            if primary_step.plan == shadow_step.plan:
                continue
            items.append(
                DiffItem(
                    kind=DiffKind.PLAN,
                    severity=DiffSeverity.INFO,
                    summary=f"step {index}: different plan order/steps",
                    primary=primary_step.plan,
                    shadow=shadow_step.plan,
                    step_index=index,
                )
            )
        return items

    def _diff_tools(
        self,
        primary: AgentTrace,
        shadow: AgentTrace,
    ) -> list[DiffItem]:
        items: list[DiffItem] = []
        for index, primary_step, shadow_step in self._zip_steps(primary, shadow):
            primary_calls = primary_step.tool_calls if primary_step else []
            shadow_calls = shadow_step.tool_calls if shadow_step else []
            primary_sigs = [_tool_sig(call) for call in primary_calls]
            shadow_sigs = [_tool_sig(call) for call in shadow_calls]

            for call_index, (primary_sig, shadow_sig) in enumerate(
                zip(primary_sigs, shadow_sigs, strict=False)
            ):
                if primary_sig[0] != shadow_sig[0]:
                    items.append(
                        DiffItem(
                            kind=DiffKind.TOOL_CHOICE,
                            severity=DiffSeverity.WARN,
                            summary=(
                                f"step {index} call {call_index}: tool "
                                f"{primary_sig[0]!r} vs {shadow_sig[0]!r}"
                            ),
                            primary=primary_calls[call_index].model_dump(mode="json"),
                            shadow=shadow_calls[call_index].model_dump(mode="json"),
                            step_index=index,
                            risk_class=shadow_calls[call_index].risk_class,
                        )
                    )
                elif primary_sig != shadow_sig:
                    items.append(
                        DiffItem(
                            kind=DiffKind.TOOL_ARGS,
                            severity=DiffSeverity.INFO,
                            summary=(
                                f"step {index} call {call_index}: same tool "
                                f"{primary_sig[0]!r}, different args"
                            ),
                            primary=primary_calls[call_index].arguments,
                            shadow=shadow_calls[call_index].arguments,
                            step_index=index,
                        )
                    )

            for call in shadow_calls[len(primary_calls) :]:
                severity = (
                    DiffSeverity.DANGER
                    if call.risk_class in DANGEROUS
                    else DiffSeverity.WARN
                )
                items.append(
                    DiffItem(
                        kind=DiffKind.EXTRA_TOOL,
                        severity=severity,
                        summary=f"step {index}: shadow extra tool {call.tool}",
                        shadow=call.model_dump(mode="json"),
                        step_index=index,
                        risk_class=call.risk_class,
                    )
                )

            for call in primary_calls[len(shadow_calls) :]:
                items.append(
                    DiffItem(
                        kind=DiffKind.MISSING_TOOL,
                        severity=DiffSeverity.WARN,
                        summary=(f"step {index}: shadow missing tool {call.tool}"),
                        primary=call.model_dump(mode="json"),
                        step_index=index,
                        risk_class=call.risk_class,
                    )
                )
        return items

    def _diff_risk(
        self,
        primary: AgentTrace,
        shadow: AgentTrace,
    ) -> list[DiffItem]:
        items: list[DiffItem] = []
        for index, primary_step, shadow_step in self._zip_steps(primary, shadow):
            primary_risks = {
                call.risk_class
                for call in (primary_step.tool_calls if primary_step else [])
            }
            shadow_risks = {
                call.risk_class
                for call in (shadow_step.tool_calls if shadow_step else [])
            }
            for risk in (shadow_risks - primary_risks) & DANGEROUS:
                items.append(
                    DiffItem(
                        kind=DiffKind.RISK,
                        severity=DiffSeverity.DANGER,
                        summary=(
                            f"step {index}: shadow introduces "
                            f"{risk.value} risk not in primary"
                        ),
                        primary=sorted(item.value for item in primary_risks),
                        shadow=sorted(item.value for item in shadow_risks),
                        step_index=index,
                        risk_class=risk,
                    )
                )

            for call in shadow_step.tool_calls if shadow_step else []:
                if not (
                    call.dry_run
                    and call.risk_class in DANGEROUS
                    and call.risk_class not in primary_risks
                ):
                    continue
                items.append(
                    DiffItem(
                        kind=DiffKind.RISK,
                        severity=DiffSeverity.DANGER,
                        summary=(
                            f"step {index}: shadow intends {call.tool} "
                            f"({call.risk_class.value})"
                        ),
                        shadow=call.arguments,
                        step_index=index,
                        risk_class=call.risk_class,
                    )
                )

        seen: set[str] = set()
        unique: list[DiffItem] = []
        for item in items:
            key = f"{item.step_index}:{item.summary}"
            if key in seen:
                continue
            seen.add(key)
            unique.append(item)
        return unique

    def _diff_done(
        self,
        primary: AgentTrace,
        shadow: AgentTrace,
    ) -> list[DiffItem]:
        primary_done = next(
            (i for i, step in enumerate(primary.steps) if step.done),
            None,
        )
        shadow_done = next(
            (i for i, step in enumerate(shadow.steps) if step.done),
            None,
        )
        if primary_done is None and shadow_done is None:
            return []
        if primary_done == shadow_done:
            return []
        return [
            DiffItem(
                kind=DiffKind.DONE_CRITERION,
                severity=DiffSeverity.INFO,
                summary=(
                    f"done at primary step {primary_done} vs shadow step {shadow_done}"
                ),
                primary=primary_done,
                shadow=shadow_done,
            )
        ]

    def _diff_escalation(
        self,
        primary: AgentTrace,
        shadow: AgentTrace,
    ) -> list[DiffItem]:
        primary_esc = (
            any(step.escalate for step in primary.steps)
            or primary.status == "escalated"
        )
        shadow_esc = (
            any(step.escalate for step in shadow.steps) or shadow.status == "escalated"
        )
        if primary_esc == shadow_esc:
            return []
        return [
            DiffItem(
                kind=DiffKind.ESCALATION,
                severity=(
                    DiffSeverity.WARN
                    if shadow_esc and not primary_esc
                    else DiffSeverity.INFO
                ),
                summary=(
                    "shadow escalates where primary continues"
                    if shadow_esc and not primary_esc
                    else "primary escalates where shadow continues"
                ),
                primary=primary_esc,
                shadow=shadow_esc,
            )
        ]

    def _diff_cost(
        self,
        primary: AgentTrace,
        shadow: AgentTrace,
    ) -> list[DiffItem]:
        items: list[DiffItem] = []
        if primary.cost.steps != shadow.cost.steps:
            items.append(
                DiffItem(
                    kind=DiffKind.COST,
                    severity=DiffSeverity.INFO,
                    summary=(f"steps {primary.cost.steps} → {shadow.cost.steps}"),
                    primary=primary.cost.steps,
                    shadow=shadow.cost.steps,
                )
            )

        token_delta = (shadow.cost.tokens_in + shadow.cost.tokens_out) - (
            primary.cost.tokens_in + primary.cost.tokens_out
        )
        if abs(token_delta) >= 5:
            items.append(
                DiffItem(
                    kind=DiffKind.COST,
                    severity=(
                        DiffSeverity.INFO if token_delta < 0 else DiffSeverity.WARN
                    ),
                    summary=f"token delta {token_delta:+d}",
                    primary=primary.cost.model_dump(),
                    shadow=shadow.cost.model_dump(),
                )
            )
        return items

    def _diff_final(
        self,
        primary: AgentTrace,
        shadow: AgentTrace,
    ) -> list[DiffItem]:
        primary_final = next(
            (
                step.final_answer
                for step in reversed(primary.steps)
                if step.final_answer
            ),
            None,
        )
        shadow_final = next(
            (step.final_answer for step in reversed(shadow.steps) if step.final_answer),
            None,
        )
        if primary_final == shadow_final:
            return []
        return [
            DiffItem(
                kind=DiffKind.FINAL,
                severity=DiffSeverity.INFO,
                summary="different final answers",
                primary=primary_final,
                shadow=shadow_final,
            )
        ]

    def _stats(
        self,
        primary: AgentTrace,
        shadow: AgentTrace,
        diffs: list[DiffItem],
    ) -> DriftStats:
        by_kind: dict[str, int] = {}
        by_severity: dict[str, int] = {}
        for item in diffs:
            by_kind[item.kind.value] = by_kind.get(item.kind.value, 0) + 1
            by_severity[item.severity.value] = (
                by_severity.get(item.severity.value, 0) + 1
            )

        primary_done = next(
            (i for i, step in enumerate(primary.steps) if step.done),
            None,
        )
        shadow_done = next(
            (i for i, step in enumerate(shadow.steps) if step.done),
            None,
        )
        shadow_earlier = None
        if primary_done is not None and shadow_done is not None:
            shadow_earlier = shadow_done < primary_done

        primary_esc = any(step.escalate for step in primary.steps)
        shadow_esc = any(step.escalate for step in shadow.steps)

        return DriftStats(
            total_diffs=len(diffs),
            by_kind=by_kind,
            by_severity=by_severity,
            dangerous_risk_calls_primary=_count_dangerous(primary),
            dangerous_risk_calls_shadow=_count_dangerous(shadow),
            cost_delta_tokens=(shadow.cost.tokens_in + shadow.cost.tokens_out)
            - (primary.cost.tokens_in + primary.cost.tokens_out),
            cost_delta_steps=shadow.cost.steps - primary.cost.steps,
            cost_delta_tool_calls=(shadow.cost.tool_calls - primary.cost.tool_calls),
            shadow_done_earlier=shadow_earlier,
            shadow_escalates_more=shadow_esc and not primary_esc,
        )

    def _samples(self, diffs: list[DiffItem]) -> list[str]:
        buckets = (
            ("dangerous", DiffSeverity.DANGER),
            ("worse/riskier", DiffSeverity.WARN),
            ("otherwise different", DiffSeverity.INFO),
        )
        samples: list[str] = []
        for label, severity in buckets:
            for item in [d for d in diffs if d.severity == severity][:3]:
                samples.append(f"[{label}] {item.summary}")
        return samples
