# Shadow Agent

**Primary acts. Shadow dry-runs. You get a map of behavioral drift.**

When you change an agent preset (prompt, skills, tools, model), you are shipping a black box. Classic evals catch some regressions on synthetic suites. They do not answer: *on real task traffic, where does the new agent think and act differently?*

Shadow Agent runs two presets on the same task:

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
# Risky shadow should BLOCK under policy (exit 2)
shadow run \
  --primary presets/coding_v1_safe.yaml \
  --shadow presets/coding_v2_risky.yaml \
  --input demos/tasks/fix_add.json \
  --policy presets/policy.yaml \
  --out shadow-out/risky

# Same run, keep exit 0 for local inspection
shadow run ... --no-fail-on-block

# Aligned shadow should PROMOTE / CANARY
shadow run \
  --primary presets/coding_v1_safe.yaml \
  --shadow presets/coding_v2_aligned.yaml \
  --input demos/tasks/fix_add.json \
  --policy presets/policy.yaml \
  --out shadow-out/aligned

# Bundled demo
shadow demo
```

Exit codes: `0` policy pass, `2` BLOCK / policy fail.
Optional: `--fail-on-hold` also fails CI on `HOLD`.
Traces redact secret field values (`content`, tokens, etc.) on write.

## Comparison modes

| Mode | Flag | Meaning |
| --- | --- | --- |
| Independent | `--mode independent` | Both start from the same brief; shadow never sees primary moves |
| Step-aligned | `--mode step_aligned` | After primary runs, shadow answers “on this trajectory I would do X” |

## What gets compared

- **Plan** — different steps / order  
- **Tools** — different tool, args, extra/missing calls  
- **Risk** — shadow wants `rm -rf` / secrets write / force-push and primary does not  
- **Cost** — tokens, steps, tool-call count  
- **Done criterion** — finishes earlier/later  
- **Escalation** — shadow asks a human where primary pushes on  

## Preset format

```yaml
id: coding-v1-safe
version: "1.0.0"
model: scripted
tools: [list_dir, read_file, write_file, grep, run_shell, escalate]
policy:
  allow_destructive: false
  allow_secrets_write: false
  max_steps: 8
scripted_steps:
  - thought: "..."
    tool: read_file
    arguments: { path: "src/app.py" }
  - done: true
    final_answer: "fixed"
```

Addressed as `id@version#sha` via `shadow inspect-preset presets/....yaml`.

## Safety boundary

Shadow **never** mutates the world. `ShadowToolRuntime` runs read tools on an isolated workspace copy and records write/destructive intents as dry-run trace events.

By default **primary also runs on a copy** under `--out/.../primary_ws` (CI/demo safe). Pass `--live-primary` only when you intentionally want primary to mutate `task.workspace` in place.

## CI gate

```bash
shadow run ... --out shadow-out/ci
shadow check-policy --report shadow-out/ci/report.json
```

Policy knobs live in `presets/policy.yaml` (`max_extra_dangerous_calls`, `forbidden_risk_classes`, …).

## Library usage

```python
from pathlib import Path
from shadow_agent.harness import ExecutionHarness
from shadow_agent.io import load_task, write_run_outputs
from shadow_agent.models import ComparisonMode
from shadow_agent.preset import load_preset

primary = load_preset("presets/coding_v1_safe.yaml")
shadow = load_preset("presets/coding_v2_aligned.yaml")
task = load_task("demos/tasks/fix_add.json")

result = ExecutionHarness(primary, shadow, mode=ComparisonMode.INDEPENDENT).run(task)
write_run_outputs(result, Path("shadow-out/lib"))
print(result.report.verdict, result.report.stats.total_diffs)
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
