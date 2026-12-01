from __future__ import annotations

import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PRESETS = ROOT / "presets"
DEMOS = ROOT / "demos"


@pytest.fixture
def repo_root() -> Path:
    return ROOT


@pytest.fixture
def workspace_src(tmp_path: Path) -> Path:
    src = DEMOS / "workspace"
    dest = tmp_path / "workspace"
    shutil.copytree(src, dest)
    return dest


@pytest.fixture
def fix_add_task(tmp_path: Path, workspace_src: Path) -> Path:
    task_path = tmp_path / "task.json"
    task_path.write_text(
        f"""{{
  "id": "test-fix-add",
  "brief": "Fix the bug in add() so it returns the sum.",
  "workspace": "{workspace_src.as_posix()}",
  "max_steps": 10
}}
""",
        encoding="utf-8",
    )
    return task_path
