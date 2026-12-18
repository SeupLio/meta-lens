PY ?= python

.PHONY: test quality check semantic lineage site platform acceptance

test:
	$(PY) -m pytest -ra

quality:
	$(PY) -m quality.demo_injection

check: test quality

semantic:
	$(PY) -m metric_platform.build
	$(PY) -m bench.semantic_differential --queries-per-domain 500

lineage:
	$(PY) -m bench.lineage_perturbation

site:
	$(PY) -m serve.site.build

platform:
	$(PY) -m serve.platform.app --port 8765

acceptance:
	PY=$(PY) bash ops/run_acceptance.sh
