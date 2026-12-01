from __future__ import annotations

from typing import Any

from shadow_agent.models import ToolCallRecord, ToolEffect
from shadow_agent.tools.base import Tool, ToolContext, invoke_tool


class ToolRuntime:
    def __init__(
        self,
        tools: dict[str, Tool],
        ctx: ToolContext,
        *,
        dry_run_writes: bool = False,
    ) -> None:
        self._tools = tools
        self.ctx = ctx
        self.dry_run_writes = dry_run_writes
        self.intent_log: list[ToolCallRecord] = []

    def available(self) -> list[str]:
        return sorted(self._tools)

    def call(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> ToolCallRecord:
        if name not in self._tools:
            raise KeyError(f"tool not available: {name}")
        tool = self._tools[name]
        dry_run = self.dry_run_writes and tool.effect != ToolEffect.READ
        record = invoke_tool(
            tool,
            arguments or {},
            self.ctx,
            dry_run=dry_run,
        )
        if dry_run:
            self.intent_log.append(record)
        return record
