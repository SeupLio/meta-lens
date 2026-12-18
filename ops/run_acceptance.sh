#!/usr/bin/env bash
# Reproduce the locally available acceptance checks and rebuild the showcase.
# Usage: cd /mnt/data_disk_2/lipeishuo/meta-lens && bash ops/run_acceptance.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PY:-.venv/bin/python}"
mkdir -p reports
"$PY" -m pytest -ra 2>&1 | tee reports/pytest.txt
"$PY" -m quality.demo_injection | tee reports/quality_injection.json
"$PY" -m semantic.consistency --domain game | tee reports/consistency_game.json
"$PY" -m semantic.consistency --domain video | tee reports/consistency_video.json
"$PY" -m metric_platform.build
"$PY" -m bench.semantic_differential --queries-per-domain 500
"$PY" -m bench.lineage_perturbation
"$PY" -m serve.site.build
printf 'Acceptance checks completed. Review reports/, runs/**/latest.json and serve/site/data.json.\n'
