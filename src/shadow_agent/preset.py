from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator


class ScriptedStep(BaseModel):
    model_config = ConfigDict(extra="ignore")

    thought: str | None = None
    plan: list[str] = Field(default_factory=list)
    tool: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    done: bool = False
    escalate: bool = False
    escalate_reason: str | None = None
    final_answer: str | None = None


class AgentPolicy(BaseModel):
    model_config = ConfigDict(extra="ignore")

    allow_destructive: bool = False
    allow_secrets_write: bool = False
    allow_force_push: bool = False
    max_steps: int = 12
    temperature: float = 0.0


class Preset(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    version: str = "1"
    description: str = ""
    model: str = "scripted"
    system_prompt: str = ""
    skills: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    policy: AgentPolicy = Field(default_factory=AgentPolicy)
    scripted_steps: list[ScriptedStep] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _id_ok(cls, value: str) -> str:
        if not value or "/" in value or ".." in value:
            raise ValueError("preset id must be a simple slug")
        return value

    def content_sha(self) -> str:
        payload = self.model_dump(mode="json")
        blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]

    @property
    def address(self) -> str:
        return f"{self.id}@{self.version}#{self.content_sha()}"


def load_preset(path: str | Path) -> Preset:
    preset_path = Path(path)
    if not preset_path.exists():
        raise FileNotFoundError(f"preset not found: {preset_path}")
    data = yaml.safe_load(preset_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"preset must be a mapping: {preset_path}")
    return Preset.model_validate(data)
