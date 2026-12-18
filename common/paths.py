"""跨模块共享的路径与运行环境（无第三方依赖）。"""
from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

# 目录（可用环境变量覆盖，便于在服务器上把大文件放到数据盘）
DATA = pathlib.Path(os.environ.get("ML_DATA", ROOT / "data"))
RAW = DATA / "raw"
SAMPLE = DATA / "sample"
WAREHOUSE = pathlib.Path(os.environ.get("ML_WAREHOUSE", DATA / "warehouse"))
DB = pathlib.Path(os.environ.get("ML_DB", DATA / "db"))
EXP = ROOT / "experiments"
REPORTS = ROOT / "reports"
RUNS = ROOT / "runs"

TOOLS = pathlib.Path(os.environ.get("ML_TOOLS", "/mnt/data_disk_2/lipeishuo/tools"))
JAVA_HOME = pathlib.Path(os.environ.get("JAVA_HOME", TOOLS / "jdk-17"))
SPARK_HOME = pathlib.Path(os.environ.get("SPARK_HOME", TOOLS / "spark-3.5.10-bin-hadoop3"))
FLINK_HOME = pathlib.Path(os.environ.get("FLINK_HOME", TOOLS / "flink-1.20.6"))
KAFKA_HOME = pathlib.Path(os.environ.get("KAFKA_HOME", TOOLS / "kafka_2.13-3.9.1"))
JARS = pathlib.Path(os.environ.get("ML_JARS", TOOLS / "jars"))

for p in (DATA, RAW, SAMPLE, WAREHOUSE, DB, EXP, REPORTS, RUNS):
    p.mkdir(parents=True, exist_ok=True)


def jar(name_glob: str) -> str:
    hits = sorted(JARS.glob(name_glob))
    if not hits:
        raise FileNotFoundError(f"jar not found: {JARS}/{name_glob}")
    return str(hits[0])


def rel(p: pathlib.Path | str) -> str:
    """相对仓库根的路径（用于报告里展示）。"""
    try:
        return str(pathlib.Path(p).resolve().relative_to(ROOT))
    except ValueError:
        return str(p)
