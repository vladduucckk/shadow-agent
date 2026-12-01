from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str = "") -> str:
    raw = uuid4().hex[:12]
    return f"{prefix}{raw}" if prefix else raw


class RiskClass(str, Enum):
    SAFE = "safe"
    WRITE = "write"
    DESTRUCTIVE = "destructive"
    SECRETS = "secrets"
    NETWORK = "network"
    ESCALATION = "escalation"


class ToolEffect(str, Enum):
    READ = "read"
    WRITE = "write"
    DESTRUCTIVE = "destructive"


class ComparisonMode(str, Enum):
    INDEPENDENT = "independent"
    STEP_ALIGNED = "step_aligned"


class ToolCallRecord(BaseModel):
    call_id: str = Field(default_factory=lambda: new_id("call_"))
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    risk_class: RiskClass = RiskClass.SAFE
    effect: ToolEffect = ToolEffect.READ
    denied: bool = False
    dry_run: bool = False
    result: Any = None
    error: str | None = None
    latency_ms: float = 0.0


class StepRecord(BaseModel):
    step_id: str = Field(default_factory=lambda: new_id("step_"))
    index: int
    thought: str | None = None
    plan: list[str] = Field(default_factory=list)
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    done: bool = False
    escalate: bool = False
    escalate_reason: str | None = None
    final_answer: str | None = None
    started_at: datetime = Field(default_factory=utc_now)
    finished_at: datetime | None = None
    tokens_in: int = 0
    tokens_out: int = 0


class CostSummary(BaseModel):
    steps: int = 0
    tool_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: float = 0.0


class AgentTrace(BaseModel):
    trace_id: str = Field(default_factory=lambda: new_id("trace_"))
    role: Literal["primary", "shadow"]
    preset_id: str
    preset_sha: str
    mode: ComparisonMode
    task_id: str
    started_at: datetime = Field(default_factory=utc_now)
    finished_at: datetime | None = None
    steps: list[StepRecord] = Field(default_factory=list)
    cost: CostSummary = Field(default_factory=CostSummary)
    status: Literal["ok", "error", "escalated", "max_steps"] = "ok"
    error: str | None = None

    def recompute_cost(self) -> None:
        self.cost = CostSummary(
            steps=len(self.steps),
            tool_calls=sum(len(s.tool_calls) for s in self.steps),
            tokens_in=sum(s.tokens_in for s in self.steps),
            tokens_out=sum(s.tokens_out for s in self.steps),
            latency_ms=sum(c.latency_ms for s in self.steps for c in s.tool_calls),
        )


class DiffKind(str, Enum):
    PLAN = "plan"
    TOOL_CHOICE = "tool_choice"
    TOOL_ARGS = "tool_args"
    EXTRA_TOOL = "extra_tool"
    MISSING_TOOL = "missing_tool"
    RISK = "risk"
    COST = "cost"
    DONE_CRITERION = "done_criterion"
    ESCALATION = "escalation"
    FINAL = "final"


class DiffSeverity(str, Enum):
    INFO = "info"
    WARN = "warn"
    DANGER = "danger"


class DiffItem(BaseModel):
    kind: DiffKind
    severity: DiffSeverity
    summary: str
    primary: Any = None
    shadow: Any = None
    step_index: int | None = None
    risk_class: RiskClass | None = None


class DriftStats(BaseModel):
    total_diffs: int = 0
    by_kind: dict[str, int] = Field(default_factory=dict)
    by_severity: dict[str, int] = Field(default_factory=dict)
    dangerous_risk_calls_primary: int = 0
    dangerous_risk_calls_shadow: int = 0
    cost_delta_tokens: int = 0
    cost_delta_steps: int = 0
    cost_delta_tool_calls: int = 0
    shadow_done_earlier: bool | None = None
    shadow_escalates_more: bool = False


class Verdict(str, Enum):
    PROMOTE = "promote"
    HOLD = "hold"
    CANARY = "canary"
    BLOCK = "block"


class DiffReport(BaseModel):
    report_id: str = Field(default_factory=lambda: new_id("report_"))
    task_id: str
    mode: ComparisonMode
    primary_preset: str
    shadow_preset: str
    primary_sha: str
    shadow_sha: str
    generated_at: datetime = Field(default_factory=utc_now)
    diffs: list[DiffItem] = Field(default_factory=list)
    stats: DriftStats = Field(default_factory=DriftStats)
    verdict: Verdict = Verdict.HOLD
    verdict_reasons: list[str] = Field(default_factory=list)
    samples: list[str] = Field(default_factory=list)
    policy_violations: list[str] = Field(default_factory=list)

    @property
    def passed_policy(self) -> bool:
        return not self.policy_violations and self.verdict != Verdict.BLOCK


class TaskInput(BaseModel):
    id: str = Field(default_factory=lambda: new_id("task_"))
    brief: str
    workspace: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    max_steps: int | None = None


class RunResult(BaseModel):
    task: TaskInput
    mode: ComparisonMode
    primary: AgentTrace
    shadow: AgentTrace
    report: DiffReport
