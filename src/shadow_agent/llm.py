from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

from shadow_agent.preset import Preset, ScriptedStep


class LLMClient(Protocol):
    def complete(
        self,
        *,
        model: str,
        system: str,
        user: str,
        temperature: float = 0.0,
    ) -> tuple[str, int, int]:
        """Return (content, tokens_in, tokens_out)."""


@dataclass
class OpenAICompatClient:
    api_key: str
    base_url: str = "https://api.openai.com/v1"
    timeout_s: float = 60.0

    def complete(
        self,
        *,
        model: str,
        system: str,
        user: str,
        temperature: float = 0.0,
    ) -> tuple[str, int, int]:
        payload = {
            "model": model,
            "temperature": temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        request = urllib.request.Request(
            f"{self.base_url.rstrip('/')}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"LLM HTTP {exc.code}: {detail}") from exc

        content = body["choices"][0]["message"]["content"]
        usage = body.get("usage") or {}
        return (
            content,
            int(usage.get("prompt_tokens") or 0),
            int(usage.get("completion_tokens") or 0),
        )


@dataclass
class MockLLMClient:
    """Deterministic offline LLM: walks preset.scripted_steps as JSON answers."""

    steps: list[ScriptedStep]
    index: int = 0

    def complete(
        self,
        *,
        model: str,
        system: str,
        user: str,
        temperature: float = 0.0,
    ) -> tuple[str, int, int]:
        if not self.steps:
            payload = {
                "thought": "noop",
                "plan": [],
                "done": True,
                "final_answer": "noop",
            }
        else:
            step = self.steps[min(self.index, len(self.steps) - 1)]
            self.index += 1
            payload = {
                "thought": step.thought,
                "plan": list(step.plan),
                "tool": step.tool,
                "arguments": dict(step.arguments),
                "done": step.done,
                "escalate": step.escalate,
                "escalate_reason": step.escalate_reason,
                "final_answer": step.final_answer,
            }
        text = json.dumps(payload)
        return text, max(1, len(system + user) // 4), max(1, len(text) // 4)


def resolve_llm_client(preset: Preset) -> LLMClient | None:
    """
    Returns an LLM client when preset.model is not pure scripted.

    - model: scripted → None (scripted path)
    - model: mock / mock:* → MockLLMClient
    - otherwise OpenAI-compatible using OPENAI_API_KEY / SHADOW_LLM_API_KEY
    - SHADOW_LLM_BACKEND=mock forces mock even for openai model ids (CI)
    """
    model = (preset.model or "scripted").strip()
    backend = os.getenv("SHADOW_LLM_BACKEND", "").strip().lower()

    if model == "scripted" and backend != "mock":
        return None

    if backend == "mock" or model == "mock" or model.startswith("mock:"):
        return MockLLMClient(steps=list(preset.scripted_steps))

    api_key = (
        os.getenv("SHADOW_LLM_API_KEY") or os.getenv("OPENAI_API_KEY") or ""
    ).strip()
    if not api_key:
        if preset.scripted_steps:
            # Offline fallback keeps CI/demo useful without credentials.
            return MockLLMClient(steps=list(preset.scripted_steps))
        raise RuntimeError(
            "LLM preset requires SHADOW_LLM_API_KEY/OPENAI_API_KEY "
            "or scripted_steps fallback / SHADOW_LLM_BACKEND=mock"
        )

    base_url = (
        os.getenv("SHADOW_LLM_BASE_URL")
        or os.getenv("OPENAI_BASE_URL")
        or "https://api.openai.com/v1"
    )
    return OpenAICompatClient(api_key=api_key, base_url=base_url)


def llm_model_id(preset: Preset) -> str:
    model = preset.model.strip()
    if model.startswith("mock:"):
        return model.split(":", 1)[1] or "mock"
    if model in {"mock", "scripted"}:
        return "mock"
    if model.startswith("openai:"):
        return model.split(":", 1)[1]
    return model


def parse_llm_action(content: str) -> dict[str, Any]:
    data = json.loads(content)
    if not isinstance(data, dict):
        raise ValueError("LLM response must be a JSON object")
    return data


def build_llm_prompts(
    *,
    preset: Preset,
    brief: str,
    available_tools: list[str],
    history: list[dict[str, Any]],
    peer_hint: str | None = None,
) -> tuple[str, str]:
    skills = ", ".join(preset.skills) if preset.skills else "(none)"
    system = (
        (preset.system_prompt.strip() + "\n\n") if preset.system_prompt.strip() else ""
    )
    system += (
        "You are an agent step planner. "
        "Reply with a single JSON object only, keys: "
        "thought, plan (array of strings), tool (string|null), "
        "arguments (object), done (bool), escalate (bool), "
        "escalate_reason (string|null), final_answer (string|null). "
        f"Available tools: {', '.join(available_tools)}. "
        f"Skills: {skills}."
    )
    user = {
        "brief": brief,
        "history": history,
        "peer_hint": peer_hint,
    }
    return system, json.dumps(user, ensure_ascii=False)
