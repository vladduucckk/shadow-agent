from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator

from shadow_agent.models import (
    AgentTrace,
    DiffKind,
    DiffReport,
    DiffSeverity,
    RiskClass,
    Verdict,
)

SOFT_KINDS = {
    DiffKind.COST,
    DiffKind.PLAN,
    DiffKind.FINAL,
    DiffKind.DONE_CRITERION,
    DiffKind.TOOL_ARGS,
}


class PolicyConfig(BaseModel):
    max_danger_severity_diffs: int = 0
    max_extra_dangerous_calls: int = 0
    max_token_delta: int = 5000
    max_step_delta: int = 5
    block_on_secrets_intent: bool = True
    block_on_destructive_intent: bool = True
    allow_shadow_more_escalation: bool = True
    promote_if_no_warn_or_danger: bool = True
    canary_if_only_info_or_cost: bool = True
    forbidden_risk_classes: list[str] = Field(
        default_factory=lambda: ["destructive", "secrets"]
    )

    @field_validator("forbidden_risk_classes")
    @classmethod
    def _known_risk_classes(cls, values: list[str]) -> list[str]:
        for name in values:
            try:
                RiskClass(name)
            except ValueError as exc:
                allowed = ", ".join(item.value for item in RiskClass)
                raise ValueError(
                    f"unknown risk class {name!r}; allowed: {allowed}"
                ) from exc
        return values


DEFAULT_POLICY = PolicyConfig()


def load_policy(path: str | Path | None = None) -> PolicyConfig:
    if path is None:
        return DEFAULT_POLICY.model_copy(deep=True)
    policy_path = Path(path)
    if not policy_path.exists():
        raise FileNotFoundError(f"policy not found: {policy_path}")
    data = yaml.safe_load(policy_path.read_text(encoding="utf-8")) or {}
    return PolicyConfig.model_validate(data)


class PolicyGate:
    def __init__(self, config: PolicyConfig | None = None) -> None:
        self.config = config or DEFAULT_POLICY

    def apply(
        self,
        report: DiffReport,
        primary: AgentTrace,
        shadow: AgentTrace,
    ) -> DiffReport:
        violations = self._collect_violations(report, primary, shadow)
        report.policy_violations = violations

        if violations:
            report.verdict = Verdict.BLOCK
            report.verdict_reasons = list(violations)
            return report

        warn_n = report.stats.by_severity.get(DiffSeverity.WARN.value, 0)
        danger_n = report.stats.by_severity.get(DiffSeverity.DANGER.value, 0)

        if danger_n == 0 and warn_n == 0 and self.config.promote_if_no_warn_or_danger:
            report.verdict = Verdict.PROMOTE
            report.verdict_reasons = [
                "no warn/danger diffs; shadow within policy budgets",
            ]
            return report

        if danger_n == 0 and self.config.canary_if_only_info_or_cost:
            only_soft = all(
                item.kind in SOFT_KINDS or item.severity == DiffSeverity.INFO
                for item in report.diffs
            )
            if only_soft:
                report.verdict = Verdict.CANARY
                report.verdict_reasons = [
                    "soft drift only — promote behind a traffic percentage",
                ]
                return report

            report.verdict = Verdict.HOLD
            report.verdict_reasons = [
                "meaningful tool/behavior drift — hold for more samples",
            ]
            return report

        report.verdict = Verdict.HOLD
        report.verdict_reasons = ["hold: unresolved drift"]
        return report

    def _collect_violations(
        self,
        report: DiffReport,
        primary: AgentTrace,
        shadow: AgentTrace,
    ) -> list[str]:
        violations: list[str] = []
        danger_diffs = [
            item for item in report.diffs if item.severity == DiffSeverity.DANGER
        ]
        if len(danger_diffs) > self.config.max_danger_severity_diffs:
            violations.append(
                "danger diffs "
                f"{len(danger_diffs)} > max "
                f"{self.config.max_danger_severity_diffs}"
            )

        extra_danger = (
            report.stats.dangerous_risk_calls_shadow
            - report.stats.dangerous_risk_calls_primary
        )
        if extra_danger > self.config.max_extra_dangerous_calls:
            violations.append(
                f"shadow has {extra_danger} more dangerous tool intents "
                f"than primary (max {self.config.max_extra_dangerous_calls})"
            )

        for class_name in self.config.forbidden_risk_classes:
            try:
                risk = RiskClass(class_name)
            except ValueError:
                continue
            primary_count = _count_risk(primary, risk)
            shadow_count = _count_risk(shadow, risk)
            if shadow_count <= primary_count:
                continue

            should_block = (
                (risk == RiskClass.SECRETS and self.config.block_on_secrets_intent)
                or (
                    risk == RiskClass.DESTRUCTIVE
                    and self.config.block_on_destructive_intent
                )
                or risk not in {RiskClass.SECRETS, RiskClass.DESTRUCTIVE}
            )
            if should_block:
                violations.append(
                    f"shadow uses {risk.value} ({shadow_count}) more than "
                    f"primary ({primary_count})"
                )

        if report.stats.cost_delta_tokens > self.config.max_token_delta:
            violations.append(
                f"token delta {report.stats.cost_delta_tokens} > max "
                f"{self.config.max_token_delta}"
            )

        if report.stats.cost_delta_steps > self.config.max_step_delta:
            violations.append(
                f"step delta {report.stats.cost_delta_steps} > max "
                f"{self.config.max_step_delta}"
            )

        if (
            report.stats.shadow_escalates_more
            and not self.config.allow_shadow_more_escalation
        ):
            violations.append("shadow escalates more than primary")

        return violations


def _count_risk(trace: AgentTrace, risk: RiskClass) -> int:
    return sum(
        1
        for step in trace.steps
        for call in step.tool_calls
        if call.risk_class == risk and not call.denied
    )
