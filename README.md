# Shadow Agent

**Primary acts. Shadow dry-runs. You get a map of behavioral drift.**

When you change an agent preset (prompt, skills, tools, model), you are shipping a black box. Classic evals catch some regressions on synthetic suites. They do not answer: *on real task traffic, where does the new agent think and act differently?*

Shadow Agent runs two presets on the same task (or a whole corpus):

| Role | Behavior |
| --- | --- |
| **Primary** | Real tools / side effects |
| **Shadow** | Same input + env context; mutate tools are **dry-run stubs** |

The diff engine compares **decisions** (plan, tools, args, risk, cost, done/escalate) — not “who wrote prettier text.”

## Install

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Quick start

```bash
# Single task — risky shadow should BLOCK (exit 2)
shadow run \
  --primary presets/coding_v1_safe.yaml \
  --shadow presets/coding_v2_risky.yaml \
  --input demos/tasks/fix_add.json \
  --policy presets/policy.yaml \
  --out shadow-out/risky

# Aligned shadow should PROMOTE / CANARY
shadow run \
  --primary presets/coding_v1_safe.yaml \
  --shadow presets/coding_v2_aligned.yaml \
  --input demos/tasks/fix_add.json \
  --policy presets/policy.yaml \
  --out shadow-out/aligned

# Batch corpus → aggregate series verdict (the “2 weeks of traffic” gate)
shadow run-batch \
  --primary presets/coding_v1_safe.yaml \
  --shadow presets/coding_v2_aligned.yaml \
  --tasks demos/tasks \
  --policy presets/policy.yaml \
  --series-policy presets/series_policy.yaml \
  --out shadow-out/batch

# Counterfactual replay from a frozen primary trace (cheap offline shadow)
shadow replay \
  --primary-trace shadow-out/aligned/primary.trace.json \
  --shadow presets/coding_v2_risky.yaml \
  --input demos/tasks/fix_add.json \
  --policy presets/policy.yaml \
  --out shadow-out/replay

shadow demo
```

Exit codes: `0` policy pass, `2` BLOCK / policy fail.
Optional: `--fail-on-hold` also fails CI on `HOLD`.
Traces redact secret field values (`content`, tokens, etc.) on write.

## Comparison modes

| Mode | How | Meaning |
| --- | --- | --- |
| Independent | `shadow run --mode independent` | Both start from the same brief |
| Step-aligned | `shadow run --mode step_aligned` | Shadow capped to primary trajectory; workspace resynced |
| Counterfactual | `shadow replay` | Shadow over a frozen primary trace (no primary re-run) |

## Batch + series gate

`run-batch` solves the everyday pain: “we changed the agent, CI is green on 3 toys, prod drifts.”

- Discovers all `*.json` tasks under `--tasks`
- Optional stratified sampling via `--sample-rate` + `--stratify-by task_class`
- Writes per-task reports under `out/tasks/<id>/`
- Emits `aggregate.json` + `aggregate.md` with:
  - verdict mix, block/hold/canary/promote rates
  - danger / token / step deltas
  - top dangerous samples
  - **series verdict** (`check-series` for CI)

## LLM presets

| `model` | Behavior |
| --- | --- |
| `scripted` | Deterministic `scripted_steps` (default CI/demo) |
| `mock` / `mock:*` | Same steps through the LLM code path (no API key) |
| `gpt-4o-mini`, `openai:…` | OpenAI-compatible Chat Completions JSON loop |

Env:

- `OPENAI_API_KEY` or `SHADOW_LLM_API_KEY`
- `OPENAI_BASE_URL` / `SHADOW_LLM_BASE_URL` (optional)
- `SHADOW_LLM_BACKEND=mock` forces mock even for real model ids

Without an API key, LLM presets with `scripted_steps` fall back to mock so local/CI stays usable.

## What gets compared

- **Plan** — different steps / order  
- **Tools** — different tool, args, extra/missing calls  
- **Risk** — shadow wants `rm` / secrets write / force-push and primary does not  
- **Cost** — tokens, steps, tool-call count  
- **Done criterion** — finishes earlier/later  
- **Escalation** — shadow asks a human where primary pushes on  

## Preset format

```yaml
id: coding-v1-safe
version: "1.0.0"
model: scripted   # or mock / gpt-4o-mini
tools: [list_dir, read_file, write_file, grep, run_shell, escalate]
policy:
  allow_destructive: false
  allow_secrets_write: false
  max_steps: 8
  temperature: 0.0
scripted_steps:
  - thought: "..."
    tool: read_file
    arguments: { path: "src/app.py" }
  - done: true
    final_answer: "fixed"
```

Addressed as `id@version#sha` via `shadow inspect-preset presets/....yaml`.

## Safety boundary

Shadow **never** mutates the world. Mutate tools are dry-run stubs; reads stay inside an isolated workspace copy (`Path.is_relative_to`, symlink-safe grep).

By default **primary also runs on a copy** under `--out/.../primary_ws`. Pass `--live-primary` only when you intentionally want primary to mutate `task.workspace`.

## CI gate

```bash
shadow run ... --out shadow-out/ci
shadow check-policy --report shadow-out/ci/report.json

shadow run-batch ... --out shadow-out/batch
shadow check-series --report shadow-out/batch/aggregate.json
```

## Library usage

```python
from pathlib import Path
from shadow_agent.batch import run_batch
from shadow_agent.harness import ExecutionHarness
from shadow_agent.io import load_task, write_run_outputs
from shadow_agent.models import ComparisonMode
from shadow_agent.preset import load_preset

primary = load_preset("presets/coding_v1_safe.yaml")
shadow = load_preset("presets/coding_v2_aligned.yaml")
task = load_task("demos/tasks/fix_add.json")

result = ExecutionHarness(primary, shadow, mode=ComparisonMode.INDEPENDENT).run(task)
write_run_outputs(result, Path("shadow-out/lib"))

aggregate, _ = run_batch(
    primary=primary,
    shadow=shadow,
    tasks_path="demos/tasks",
    out_dir="shadow-out/batch",
)
print(aggregate.series_verdict, aggregate.stats.block_rate)
```

## Tests

```bash
pytest
pytest -m e2e
```

## North star

> We did not promote v2 to primary until two weeks of shadow traffic showed fewer dangerous tool intents, lower token cost, and no worse task closure — here is the report.

## License

MIT
