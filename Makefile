.PHONY: install test e2e demo demo-aligned lint

install:
	python -m venv .venv
	. .venv/bin/activate && pip install -e ".[dev]"

test:
	. .venv/bin/activate && pytest -v

e2e:
	. .venv/bin/activate && pytest -v -m e2e

demo:
	. .venv/bin/activate && shadow demo --out shadow-out/demo

demo-aligned:
	. .venv/bin/activate && shadow run \
		--primary presets/coding_v1_safe.yaml \
		--shadow presets/coding_v2_aligned.yaml \
		--input demos/tasks/fix_add.json \
		--policy presets/policy.yaml \
		--out shadow-out/aligned
