#!/usr/bin/env bash
# 一次性环境准备（用户空间）：venv + 依赖 + 本地 pyspark + 仓库可编辑安装
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$ROOT/infra/env.sh"
PIP_MIRROR="${PIP_MIRROR:-https://pypi.tuna.tsinghua.edu.cn/simple}"

if [ ! -x "$ROOT/.venv/bin/python" ]; then
  echo "[env] create venv"
  python3 -m venv "$ROOT/.venv"
fi
PY="$ROOT/.venv/bin/python"
"$PY" -m pip install -q --upgrade pip -i "$PIP_MIRROR"

echo "[env] install deps"
"$PY" -m pip install -q -i "$PIP_MIRROR" \
  "pydantic>=2.7" "pyyaml>=6" "sqlglot>=25.0" "duckdb>=1.0" "pandas>=2.2" "numpy<2.2" \
  "scipy>=1.13" "statsmodels>=0.14" "scikit-learn>=1.5" "lightgbm>=4.3" "matplotlib>=3.8" \
  "httpx>=0.27" "jinja2>=3.1" "rich>=13.7" "pyarrow>=16" "pytest>=8" "pytest-cov>=5" \
  "psutil>=5.9" "tabulate>=0.9"

# 与集群同版本的 pyspark（从 Spark 发行包的 python 目录安装，避免版本漂移）
if ! "$PY" -c "import pyspark, sys; sys.exit(0 if pyspark.__version__=='3.5.10' else 1)" 2>/dev/null; then
  echo "[env] install pyspark from $SPARK_HOME/python"
  "$PY" -m pip install -q -i "$PIP_MIRROR" "$SPARK_HOME/python"
fi

echo "[env] editable install meta-lens"
"$PY" -m pip install -q -e "$ROOT" -i "$PIP_MIRROR" --no-deps

echo "[env] done"
"$PY" - <<'EOF'
import sys, duckdb, pandas, sqlglot, pyspark
print("python", sys.version.split()[0], "| duckdb", duckdb.__version__, "| pandas", pandas.__version__,
      "| sqlglot", sqlglot.__version__, "| pyspark", pyspark.__version__)
EOF
