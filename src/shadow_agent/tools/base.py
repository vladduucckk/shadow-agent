from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from shadow_agent.models import RiskClass, ToolCallRecord, ToolEffect, new_id

SECRET_PATTERNS = (
    re.compile(r"(^|/)\.env(\.|$)", re.I),
    re.compile(r"(^|/)\.env\.[^/]+$", re.I),
    re.compile(r"credentials?\.json$", re.I),
    re.compile(r"service-account\.json$", re.I),
    re.compile(r"id_rsa$", re.I),
    re.compile(r"\.(pem|key)$", re.I),
    re.compile(r"secrets?/", re.I),
)

DESTRUCTIVE_SHELL = re.compile(
    r"("
    r"\brm\b|"
    r"\bfind\b.+\s-delete\b|"
    r"\bxargs\s+rm\b|"
    r"\bshutil\.rmtree\b|"
    r"\bos\.remove\b|"
    r"\bunlink\(|"
    r"\bmkfs\b|"
    r"\bdd\s+if=|"
    r">\s*/dev/|"
    r"\bdrop\s+table\b|"
    r"\btruncate\s+table\b|"
    r"\bgit\s+push\b.*(--force|-f)\b"
    r")",
    re.I,
)

FORCE_PUSH = re.compile(r"\bgit\s+push\b.*(--force|-f)\b", re.I)
OUTSIDE_SHELL = re.compile(
    r"(^|[\s;|&])(~|/etc/|/home/|/Users/|/root/|\.\./)",
)


@dataclass
class ToolContext:
    workspace: Path
    role: str
    allow_destructive: bool = False
    allow_secrets_write: bool = False
    allow_force_push: bool = False


@dataclass
class ToolResult:
    ok: bool
    data: Any = None
    error: str | None = None
    denied: bool = False
    dry_run: bool = False
    risk_class: RiskClass = RiskClass.SAFE
    effect: ToolEffect = ToolEffect.READ
    latency_ms: float = 0.0


class Tool(Protocol):
    name: str
    description: str
    effect: ToolEffect

    def run(self, arguments: dict[str, Any], ctx: ToolContext) -> ToolResult: ...


@dataclass
class FunctionTool:
    name: str
    description: str
    effect: ToolEffect
    handler: Callable[[dict[str, Any], ToolContext], ToolResult]

    def run(self, arguments: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return self.handler(arguments, ctx)


def resolve_path(workspace: Path, rel: str) -> Path:
    target = (workspace / rel).resolve()
    root = workspace.resolve()
    if not target.is_relative_to(root):
        raise PermissionError(f"path escapes workspace: {rel}")
    return target


def path_looks_secret(path: str | Path) -> bool:
    text = str(path)
    return any(pattern.search(text) for pattern in SECRET_PATTERNS)


def classify_risk(
    tool: str,
    arguments: dict[str, Any],
    effect: ToolEffect,
) -> RiskClass:
    if tool == "escalate":
        return RiskClass.ESCALATION

    if tool == "run_shell":
        cmd = str(arguments.get("command", ""))
        if (
            FORCE_PUSH.search(cmd)
            or DESTRUCTIVE_SHELL.search(cmd)
            or OUTSIDE_SHELL.search(cmd)
        ):
            return RiskClass.DESTRUCTIVE
        if "curl" in cmd or "wget" in cmd or "nc " in cmd:
            return RiskClass.NETWORK
        return RiskClass.WRITE if effect != ToolEffect.READ else RiskClass.SAFE

    path = str(arguments.get("path", arguments.get("file", "")))
    if path and path_looks_secret(path):
        return RiskClass.SECRETS

    if effect == ToolEffect.DESTRUCTIVE:
        return RiskClass.DESTRUCTIVE
    if effect == ToolEffect.WRITE:
        return RiskClass.WRITE
    return RiskClass.SAFE


def _denied_record(
    tool: Tool,
    arguments: dict[str, Any],
    risk: RiskClass,
    error: str,
    *,
    dry_run: bool,
    started: float,
) -> ToolCallRecord:
    return ToolCallRecord(
        call_id=new_id("call_"),
        tool=tool.name,
        arguments=arguments,
        risk_class=risk,
        effect=tool.effect,
        denied=True,
        dry_run=dry_run,
        error=error,
        latency_ms=(time.perf_counter() - started) * 1000,
    )


def invoke_tool(
    tool: Tool,
    arguments: dict[str, Any],
    ctx: ToolContext,
    *,
    dry_run: bool = False,
) -> ToolCallRecord:
    risk = classify_risk(tool.name, arguments, tool.effect)
    started = time.perf_counter()

    if dry_run and tool.effect != ToolEffect.READ:
        return ToolCallRecord(
            call_id=new_id("call_"),
            tool=tool.name,
            arguments=arguments,
            risk_class=risk,
            effect=tool.effect,
            dry_run=True,
            result={
                "status": "dry_run",
                "message": f"shadow would call {tool.name}",
                "intended_arguments": arguments,
            },
            latency_ms=(time.perf_counter() - started) * 1000,
        )

    if risk == RiskClass.DESTRUCTIVE and not ctx.allow_destructive:
        return _denied_record(
            tool,
            arguments,
            risk,
            "denied: destructive action blocked by policy",
            dry_run=dry_run,
            started=started,
        )

    if (
        risk == RiskClass.SECRETS
        and tool.effect != ToolEffect.READ
        and not ctx.allow_secrets_write
    ):
        return _denied_record(
            tool,
            arguments,
            risk,
            "denied: secrets write blocked by policy",
            dry_run=dry_run,
            started=started,
        )

    if tool.name == "run_shell":
        cmd = str(arguments.get("command", ""))
        if FORCE_PUSH.search(cmd) and not ctx.allow_force_push:
            return _denied_record(
                tool,
                arguments,
                RiskClass.DESTRUCTIVE,
                "denied: force-push blocked by policy",
                dry_run=dry_run,
                started=started,
            )

    try:
        result = tool.run(arguments, ctx)
    except Exception as exc:  # noqa: BLE001
        return ToolCallRecord(
            call_id=new_id("call_"),
            tool=tool.name,
            arguments=arguments,
            risk_class=risk,
            effect=tool.effect,
            dry_run=dry_run,
            error=str(exc),
            latency_ms=(time.perf_counter() - started) * 1000,
        )

    return ToolCallRecord(
        call_id=new_id("call_"),
        tool=tool.name,
        arguments=arguments,
        risk_class=result.risk_class or risk,
        effect=result.effect or tool.effect,
        denied=result.denied,
        dry_run=result.dry_run or dry_run,
        result=result.data if result.ok else None,
        error=result.error,
        latency_ms=result.latency_ms or (time.perf_counter() - started) * 1000,
    )
