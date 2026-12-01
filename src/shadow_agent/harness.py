from __future__ import annotations

import shutil
from pathlib import Path

from shadow_agent.agent import run_agent
from shadow_agent.diff.engine import DiffEngine
from shadow_agent.io import redact_trace
from shadow_agent.models import ComparisonMode, RunResult, TaskInput
from shadow_agent.policy.gate import PolicyGate, load_policy
from shadow_agent.preset import Preset
from shadow_agent.tools.base import ToolContext
from shadow_agent.tools.builtin import build_toolset
from shadow_agent.tools.proxy import ToolRuntime


class ExecutionHarness:
    def __init__(
        self,
        primary: Preset,
        shadow: Preset,
        *,
        mode: ComparisonMode = ComparisonMode.INDEPENDENT,
        policy_path: str | Path | None = None,
        live_primary: bool = False,
    ) -> None:
        self.primary = primary
        self.shadow = shadow
        self.mode = mode
        self.policy = load_policy(policy_path)
        self.live_primary = live_primary
        self.diff_engine = DiffEngine()
        self.policy_gate = PolicyGate(self.policy)

    def run(
        self,
        task: TaskInput,
        *,
        work_root: str | Path | None = None,
    ) -> RunResult:
        root = Path(work_root) if work_root else Path.cwd() / ".shadow-runs" / task.id
        root.mkdir(parents=True, exist_ok=True)

        primary_ws, shadow_ws = self._prepare_workspaces(task, root)

        primary_rt = ToolRuntime(
            build_toolset(self.primary.tools or None),
            self._tool_ctx(primary_ws, "primary", self.primary),
            dry_run_writes=False,
        )
        shadow_rt = ToolRuntime(
            build_toolset(self.shadow.tools or None),
            self._tool_ctx(shadow_ws, "shadow", self.shadow),
            dry_run_writes=True,
        )

        primary_trace = run_agent(
            self.primary,
            "primary",
            self.mode,
            task,
            primary_rt,
        )

        if self.mode == ComparisonMode.STEP_ALIGNED:
            self._resync_shadow_workspace(primary_ws, shadow_ws)
            shadow_rt = ToolRuntime(
                build_toolset(self.shadow.tools or None),
                self._tool_ctx(shadow_ws, "shadow", self.shadow),
                dry_run_writes=True,
            )
            shadow_trace = run_agent(
                self.shadow,
                "shadow",
                self.mode,
                task,
                shadow_rt,
                peer_steps=primary_trace.steps,
            )
        else:
            shadow_trace = run_agent(
                self.shadow,
                "shadow",
                self.mode,
                task,
                shadow_rt,
            )

        report = self.diff_engine.compare(
            primary_trace,
            shadow_trace,
            task_id=task.id,
        )
        report = self.policy_gate.apply(report, primary_trace, shadow_trace)

        primary_safe = redact_trace(primary_trace)
        shadow_safe = redact_trace(shadow_trace)
        (root / "primary.trace.json").write_text(
            primary_safe.model_dump_json(indent=2),
            encoding="utf-8",
        )
        (root / "shadow.trace.json").write_text(
            shadow_safe.model_dump_json(indent=2),
            encoding="utf-8",
        )
        (root / "report.json").write_text(
            report.model_dump_json(indent=2),
            encoding="utf-8",
        )

        return RunResult(
            task=task,
            mode=self.mode,
            primary=primary_trace,
            shadow=shadow_trace,
            report=report,
        )

    def _tool_ctx(
        self,
        workspace: Path,
        role: str,
        preset: Preset,
    ) -> ToolContext:
        return ToolContext(
            workspace=workspace,
            role=role,
            allow_destructive=preset.policy.allow_destructive,
            allow_secrets_write=preset.policy.allow_secrets_write,
            allow_force_push=preset.policy.allow_force_push,
        )

    def _prepare_workspaces(
        self,
        task: TaskInput,
        work_root: Path,
    ) -> tuple[Path, Path]:
        primary_ws = work_root / "primary_ws"
        shadow_ws = work_root / "shadow_ws"
        for path in (primary_ws, shadow_ws):
            if path.exists():
                shutil.rmtree(path)

        if not task.workspace:
            primary_ws.mkdir(parents=True, exist_ok=True)
            shutil.copytree(primary_ws, shadow_ws)
            return primary_ws, shadow_ws

        src = Path(task.workspace).resolve()
        if not src.exists():
            raise FileNotFoundError(f"workspace not found: {src}")

        if self.live_primary:
            primary_ws = src
        else:
            shutil.copytree(src, primary_ws)

        shutil.copytree(src, shadow_ws)
        return primary_ws, shadow_ws

    @staticmethod
    def _resync_shadow_workspace(primary_ws: Path, shadow_ws: Path) -> None:
        if shadow_ws.exists():
            shutil.rmtree(shadow_ws)
        shutil.copytree(primary_ws, shadow_ws)
