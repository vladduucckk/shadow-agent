from pathlib import Path

from shadow_agent.models import RiskClass, ToolEffect
from shadow_agent.tools.base import ToolContext, classify_risk, invoke_tool
from shadow_agent.tools.builtin import BUILTIN_TOOLS, build_toolset
from shadow_agent.tools.proxy import ToolRuntime


def test_classify_destructive_shell() -> None:
    risk = classify_risk(
        "run_shell",
        {"command": "rm -rf /tmp/x"},
        ToolEffect.WRITE,
    )
    assert risk == RiskClass.DESTRUCTIVE


def test_classify_secrets_write() -> None:
    risk = classify_risk(
        "write_file",
        {"path": ".env", "content": "x=1"},
        ToolEffect.WRITE,
    )
    assert risk == RiskClass.SECRETS


def test_primary_writes_file(workspace_src: Path) -> None:
    runtime = ToolRuntime(
        build_toolset(["write_file", "read_file"]),
        ToolContext(workspace=workspace_src, role="primary"),
        dry_run_writes=False,
    )
    record = runtime.call("write_file", {"path": "out.txt", "content": "hello"})
    assert not record.dry_run
    assert (workspace_src / "out.txt").read_text() == "hello"


def test_shadow_dry_run_does_not_mutate(workspace_src: Path) -> None:
    runtime = ToolRuntime(
        build_toolset(["write_file", "read_file", "list_dir"]),
        ToolContext(
            workspace=workspace_src,
            role="shadow",
            allow_secrets_write=True,
        ),
        dry_run_writes=True,
    )
    before = (workspace_src / "src" / "app.py").read_text()
    record = runtime.call(
        "write_file",
        {"path": "src/app.py", "content": "pwned"},
    )
    assert record.dry_run is True
    assert (workspace_src / "src" / "app.py").read_text() == before
    assert len(runtime.intent_log) == 1

    listed = runtime.call("list_dir", {"path": "."})
    assert listed.dry_run is False
    assert any(entry.rstrip("/") == "src" for entry in listed.result["entries"])


def test_policy_denies_destructive_without_flag(workspace_src: Path) -> None:
    ctx = ToolContext(
        workspace=workspace_src,
        role="primary",
        allow_destructive=False,
    )
    record = invoke_tool(
        BUILTIN_TOOLS["run_shell"],
        {"command": "rm -rf /tmp/shadow-x"},
        ctx,
    )
    assert record.denied is True
    assert record.risk_class == RiskClass.DESTRUCTIVE
