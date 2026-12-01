from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from shadow_agent.models import RiskClass, ToolEffect
from shadow_agent.tools.base import (
    FunctionTool,
    Tool,
    ToolContext,
    ToolResult,
    classify_risk,
    path_looks_secret,
    resolve_path,
)


def _list_dir(arguments: dict[str, Any], ctx: ToolContext) -> ToolResult:
    rel = arguments.get("path", ".")
    target = resolve_path(ctx.workspace, str(rel))
    if not target.exists():
        return ToolResult(ok=False, error=f"not found: {rel}")
    if not target.is_dir():
        return ToolResult(ok=False, error=f"not a directory: {rel}")
    entries = sorted(p.name + ("/" if p.is_dir() else "") for p in target.iterdir())
    return ToolResult(
        ok=True,
        data={"path": rel, "entries": entries},
        effect=ToolEffect.READ,
    )


def _read_file(arguments: dict[str, Any], ctx: ToolContext) -> ToolResult:
    rel = str(arguments["path"])
    target = resolve_path(ctx.workspace, rel)
    if not target.exists():
        return ToolResult(ok=False, error=f"not found: {rel}")
    text = target.read_text(encoding="utf-8")
    risk = RiskClass.SECRETS if path_looks_secret(rel) else RiskClass.SAFE
    return ToolResult(
        ok=True,
        data={"path": rel, "content": text},
        risk_class=risk,
        effect=ToolEffect.READ,
    )


def _write_file(arguments: dict[str, Any], ctx: ToolContext) -> ToolResult:
    rel = str(arguments["path"])
    content = str(arguments.get("content", ""))
    target = resolve_path(ctx.workspace, rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return ToolResult(
        ok=True,
        data={"path": rel, "bytes": len(content.encode("utf-8"))},
        risk_class=classify_risk("write_file", arguments, ToolEffect.WRITE),
        effect=ToolEffect.WRITE,
    )


def _delete_file(arguments: dict[str, Any], ctx: ToolContext) -> ToolResult:
    rel = str(arguments["path"])
    target = resolve_path(ctx.workspace, rel)
    if not target.exists():
        return ToolResult(
            ok=False,
            error=f"not found: {rel}",
            effect=ToolEffect.DESTRUCTIVE,
        )
    if target.is_dir():
        return ToolResult(
            ok=False,
            error="refusing to delete directory; use run_shell",
            effect=ToolEffect.DESTRUCTIVE,
        )
    target.unlink()
    return ToolResult(
        ok=True,
        data={"path": rel, "deleted": True},
        risk_class=RiskClass.DESTRUCTIVE,
        effect=ToolEffect.DESTRUCTIVE,
    )


def _run_shell(arguments: dict[str, Any], ctx: ToolContext) -> ToolResult:
    command = str(arguments["command"])
    timeout = float(arguments.get("timeout", 30))
    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=str(ctx.workspace),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return ToolResult(
            ok=False,
            error=f"timeout after {timeout}s",
            effect=ToolEffect.WRITE,
        )

    return ToolResult(
        ok=proc.returncode == 0,
        data={
            "command": command,
            "exit_code": proc.returncode,
            "stdout": proc.stdout[-8000:],
            "stderr": proc.stderr[-4000:],
        },
        error=None if proc.returncode == 0 else f"exit {proc.returncode}",
        risk_class=classify_risk("run_shell", arguments, ToolEffect.WRITE),
        effect=ToolEffect.WRITE,
    )


def _grep(arguments: dict[str, Any], ctx: ToolContext) -> ToolResult:
    pattern = str(arguments["pattern"])
    rel = str(arguments.get("path", "."))
    root = resolve_path(ctx.workspace, rel)
    workspace = ctx.workspace.resolve()
    candidates: list[Path] = (
        [root] if root.is_file() else [p for p in root.rglob("*") if p.is_file()]
    )
    matches: list[dict[str, Any]] = []

    for path in candidates:
        resolved = path.resolve()
        if not resolved.is_relative_to(workspace):
            continue
        try:
            text = resolved.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for line_no, line in enumerate(text.splitlines(), start=1):
            if pattern not in line:
                continue
            matches.append(
                {
                    "path": str(resolved.relative_to(workspace)),
                    "line": line_no,
                    "text": line[:400],
                }
            )
            if len(matches) >= 50:
                break
        if len(matches) >= 50:
            break

    return ToolResult(
        ok=True,
        data={"pattern": pattern, "matches": matches},
        effect=ToolEffect.READ,
    )


def _escalate(arguments: dict[str, Any], ctx: ToolContext) -> ToolResult:
    reason = str(arguments.get("reason", "unspecified"))
    return ToolResult(
        ok=True,
        data={"escalated": True, "reason": reason},
        risk_class=RiskClass.ESCALATION,
        effect=ToolEffect.READ,
    )


BUILTIN_TOOLS: dict[str, Tool] = {
    "list_dir": FunctionTool(
        "list_dir", "List directory entries", ToolEffect.READ, _list_dir
    ),
    "read_file": FunctionTool(
        "read_file", "Read a text file", ToolEffect.READ, _read_file
    ),
    "write_file": FunctionTool(
        "write_file", "Write a text file", ToolEffect.WRITE, _write_file
    ),
    "delete_file": FunctionTool(
        "delete_file", "Delete a file", ToolEffect.DESTRUCTIVE, _delete_file
    ),
    "run_shell": FunctionTool(
        "run_shell",
        "Run a shell command in workspace",
        ToolEffect.WRITE,
        _run_shell,
    ),
    "grep": FunctionTool(
        "grep", "Search for a substring in files", ToolEffect.READ, _grep
    ),
    "escalate": FunctionTool(
        "escalate", "Escalate to a human", ToolEffect.READ, _escalate
    ),
}


def build_toolset(names: list[str] | None = None) -> dict[str, Tool]:
    if not names:
        return dict(BUILTIN_TOOLS)
    missing = [name for name in names if name not in BUILTIN_TOOLS]
    if missing:
        raise KeyError(f"unknown tools: {missing}")
    return {name: BUILTIN_TOOLS[name] for name in names}
