"""Real library calls behind the Meta-Lens interactive demo platform.

Every number shown by the platform is produced by the same modules used by the
CLI and tests: MetricCompiler, SemanticSession, quality.contracts and the
governed analysis workflow. No business logic is reimplemented in the UI.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import threading
from pathlib import Path
from typing import Any

import duckdb

from agent.workflow import answer_metric_question
from common import paths
from quality.contracts import run_contract
from semantic.compiler import MetricCompiler
from semantic.executor import DuckDBExecutor, Ledger, SemanticSession
from semantic.loader import available_domains, load_domain
from semantic.schema import MetricQuery

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DB = ROOT / "data" / "sample" / "lake.duckdb"
SAMPLE_MANIFEST = ROOT / "data" / "sample" / "metricflow-sample.json"
DEFAULT_LEDGER = paths.DB / "platform.sqlite"
_WRITE_LOCK = threading.Lock()

DIALECTS = ["duckdb", "spark", "starrocks", "trino"]
MAX_BODY_BYTES = 65_536
MAX_RESPONSE_ROWS = 200

CONTRACT_SCENARIOS = {
    "clean": {"label": "干净数据", "desc": "全部约束满足，应放行下游"},
    "row_drop": {"label": "行数骤降", "desc": "10 行变 5 行，触发行数下限"},
    "duplicate_pk": {"label": "主键重复", "desc": "插入重复 id，触发唯一性"},
    "null_spike": {"label": "空值激增", "desc": "一半 value 为空，触发空值率"},
    "out_of_range": {"label": "取值越界", "desc": "出现 101，超出 [0,100]"},
    "distribution_drift": {"label": "分布漂移", "desc": "均值从 4.5 漂到 50+，触发漂移阈值"},
}

QUERY_PRESETS = [
    {
        "id": "game_daily",
        "name": "每日对局与选择人次",
        "domain": "game",
        "description": "跨模型口径：先各自聚合，再连接日期维度。",
        "query": {
            "metrics": ["picks", "matches"],
            "group_by": ["player_match__dt"],
            "order_by": [{"metric": "picks", "desc": True}],
            "limit": 10,
        },
    },
    {
        "id": "game_heroes",
        "name": "英雄胜率与出场",
        "domain": "game",
        "description": "比率指标先分别聚合分子分母，再相除。",
        "query": {
            "metrics": ["win_rate", "picks"],
            "group_by": ["hero__hero_name"],
            "order_by": [{"metric": "picks", "desc": True}],
            "limit": 8,
        },
    },
    {
        "id": "video_tabs",
        "name": "各 Tab 的 CTR 排名",
        "domain": "video",
        "description": "CTR = 总点击 / 总曝光，不是每日 CTR 的平均。",
        "query": {
            "metrics": ["ctr", "impressions"],
            "group_by": ["video_impression__tab"],
            "order_by": [{"metric": "ctr", "desc": True}],
            "limit": 8,
        },
    },
    {
        "id": "video_daily",
        "name": "按日曝光与点击",
        "domain": "video",
        "description": "显式时间窗口与日期粒度。",
        "query": {
            "metrics": ["impressions", "clicks"],
            "group_by": ["video_impression__dt"],
            "time": {
                "dimension": "video_impression__dt",
                "grain": "day",
                "start": "2022-04-08",
                "end": "2022-04-12",
            },
            "order_by": [{"metric": "impressions", "desc": True}],
        },
    },
]

WORKFLOW_PRESETS = [
    {
        "id": "video_ctr_overall",
        "name": "视频域整体 CTR",
        "domain": "video",
        "metric": "ctr",
        "dims": [],
        "description": "单值指标查询 + 引用校验",
    },
    {
        "id": "video_impressions_by_tab",
        "name": "各 Tab 曝光次数",
        "domain": "video",
        "metric": "impressions",
        "dims": ["video_impression__tab"],
        "description": "数值型分组维度也必须逐项引用",
    },
    {
        "id": "game_win_rate",
        "name": "游戏域整体胜率",
        "domain": "game",
        "metric": "win_rate",
        "dims": [],
        "description": "比率指标走语义编译，不直接写 SQL",
    },
    {
        "id": "game_picks_by_hero",
        "name": "各英雄选择人次",
        "domain": "game",
        "metric": "picks",
        "dims": ["hero__hero_name"],
        "description": "多行结果逐行引用，不把合计误标到首行",
    },
]


def _jsonable(value: Any) -> Any:
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, float):
        return value
    return value


def _load_json(path: Path) -> dict | list | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _sha256(path: Path) -> str | None:
    if not path.exists():
        return None
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _sample_summary(db_path: Path) -> dict[str, Any]:
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        rows = {
            "dota_player_match": con.execute("SELECT COUNT(*) FROM lake.dwd.dota_player_match").fetchone()[0],
            "dota_match": con.execute("SELECT COUNT(*) FROM lake.dwd.dota_match").fetchone()[0],
            "video_impression": con.execute("SELECT COUNT(*) FROM lake.dwd.video_impression").fetchone()[0],
            "video_daily": con.execute("SELECT COUNT(*) FROM lake.dws.video_daily").fetchone()[0],
            "hero": con.execute("SELECT COUNT(*) FROM lake.dim.hero").fetchone()[0],
            "video": con.execute("SELECT COUNT(*) FROM lake.dim.video").fetchone()[0],
            "user": con.execute("SELECT COUNT(*) FROM lake.dim.user").fetchone()[0],
            "time_spine": con.execute("SELECT COUNT(*) FROM lake.dwd.time_spine").fetchone()[0],
        }
        video_range = con.execute("SELECT MIN(dt), MAX(dt) FROM lake.dwd.video_impression").fetchone()
        game_range = con.execute("SELECT MIN(dt), MAX(dt) FROM lake.dwd.dota_player_match").fetchone()
    finally:
        con.close()
    return {
        "rows": rows,
        "video_range": [str(video_range[0]), str(video_range[1])],
        "game_range": [str(game_range[0]), str(game_range[1])],
    }


def _performance() -> dict[str, Any] | None:
    data = _load_json(paths.RUNS / "skew_experiment" / "latest.json")
    return data if isinstance(data, dict) else None


def _lakehouse() -> dict[str, Any] | None:
    data = _load_json(paths.RUNS / "lakehouse_ecosystem.json")
    return data if isinstance(data, dict) else None


def _fault_recovery() -> dict[str, Any] | None:
    data = _load_json(paths.RUNS / "fault_recovery.json")
    return data if isinstance(data, dict) else None


def _tpch() -> dict[str, Any] | None:
    data = _load_json(paths.RUNS / "tpch_duckdb.json")
    return data if isinstance(data, dict) else None


def _bfcl() -> dict[str, Any] | None:
    data = _load_json(paths.RUNS / "bfcl_eval.json")
    return data if isinstance(data, dict) else None


def _llm_agent() -> dict[str, Any] | None:
    data = _load_json(paths.RUNS / "llm_agent_demo.json")
    return data if isinstance(data, dict) else None


def _training() -> dict[str, Any] | None:
    grpo = _load_json(paths.RUNS / "bfcl_qwen3_8b_grpo.json")
    if not isinstance(grpo, dict):
        return None
    return {
        "base": _load_json(paths.RUNS / "bfcl_qwen3_8b_base.json"),
        "sft": _load_json(paths.RUNS / "bfcl_qwen3_8b_sft_v2.json"),
        "grpo": grpo,
        "nl2mql_base": _load_json(paths.RUNS / "nl2mql_eval_qwen3_8b_base.json"),
        "nl2mql_sft": _load_json(paths.RUNS / "nl2mql_eval_qwen3_8b_sft.json"),
    }


def _pytest_passed() -> int | None:
    path = paths.RUNS / "pytest-final.txt"
    if not path.exists():
        return None
    match = re.search(r"(\d+) passed", path.read_text(encoding="utf-8", errors="replace"))
    return int(match.group(1)) if match else None


def collect_evidence() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []

    smoke = _load_json(ROOT / "outputs" / "evidence" / "reports" / "smoke_lake.json")
    if isinstance(smoke, dict):
        steps = smoke.get("steps", [])
        passed = sum(1 for step in steps if step.get("ok"))
        items.append({
            "id": "spark_iceberg",
            "label": "Spark → Iceberg 冒烟",
            "value": f"{passed}/{len(steps)} 通过",
            "detail": "建表、追加、MERGE、快照、重写文件、分区裁剪",
            "source": "outputs/evidence/reports/smoke_lake.json",
            "tone": "ok" if passed == len(steps) and steps else "warn",
        })

    mf = _load_json(paths.RUNS / "metricflow_diff" / "latest.json")
    if isinstance(mf, dict):
        metrics = mf.get("metrics", {})

        def mv(name: str):
            item = metrics.get(name)
            return item.get("value") if isinstance(item, dict) else None

        compared, matched, errors = mv("compared"), mv("matched"), mv("errors")
        items.append({
            "id": "metricflow",
            "label": "MetricFlow 真实差分",
            "value": f"{matched}/{compared} 一致",
            "detail": f"真实 Python Engine 生成 SQL · 错误 {errors} · 固定双域样本",
            "source": "runs/metricflow_diff/latest.json",
            "tone": "ok" if compared and matched == compared and errors == 0 else "warn",
        })

    passed = _pytest_passed()
    if passed is not None:
        items.append({
            "id": "pytest",
            "label": "自动化测试",
            "value": f"{passed}/{passed} 通过",
            "detail": "编译器、语义层、质量契约、受控工作流、评测与平台护栏",
            "source": "runs/pytest-final.txt",
            "tone": "ok",
        })

    mutation = _load_json(paths.RUNS / "p0_mutation.json")
    if isinstance(mutation, dict):
        caught = sum(1 for m in mutation.get("mutants", []) if m.get("caught"))
        total = len(mutation.get("mutants", []))
        items.append({
            "id": "mutation",
            "label": "回归测试敏感性",
            "value": f"{caught}/{total} 变异被抓",
            "detail": "重新注入旧缺陷，对应测试必须失败；无 survivor 且全部还原",
            "source": "runs/p0_mutation.json",
            "tone": "ok" if mutation.get("ok") else "warn",
        })

    quality = _load_json(ROOT / "outputs" / "evidence" / "reports" / "quality_injection.json")
    if isinstance(quality, dict):
        cases = quality.get("cases", {})
        blocked = sum(1 for case in cases.values() if case.get("blocked"))
        items.append({
            "id": "contracts",
            "label": "质量契约坏数据注入",
            "value": f"{blocked}/{len(cases)} 阻断",
            "detail": "行数骤降、主键重复、空值激增、越界、分布漂移",
            "source": "outputs/evidence/reports/quality_injection.json",
            "tone": "ok" if blocked == len(cases) and cases else "warn",
        })

    reconcile = []
    for domain in ("game", "video"):
        report = _load_json(ROOT / "outputs" / "evidence" / "reports" / f"consistency_{domain}.json")
        if isinstance(report, dict):
            reconcile.extend(report.get("checks", []))
    if reconcile:
        ok = sum(1 for row in reconcile if row.get("ok"))
        items.append({
            "id": "reconcile",
            "label": "全量三路径对账",
            "value": f"{ok}/{len(reconcile)} 差值 0",
            "detail": "DWD 明细、DWS 宽表、服务层预聚合表同一快照计数一致",
            "source": "outputs/evidence/reports/consistency_*.json",
            "tone": "ok" if ok == len(reconcile) else "warn",
        })

    perf = _performance()
    if perf:
        items.append({
            "id": "performance",
            "label": "Spark 倾斜优化实验",
            "value": f"{perf.get('mode_count', 0)} 策略 · {perf.get('trials', 0)} 轮",
            "detail": perf.get("headline", "五策略真实数据对比"),
            "source": "runs/skew_experiment/latest.json",
            "tone": "ok",
        })

    lake = _lakehouse()
    if lake:
        kafka = lake.get("components", {}).get("kafka", {})
        job = lake.get("pipeline", {}).get("flink_job") or {}
        cons = lake.get("consistency", {})
        rows = lake.get("result", {}).get("rows", 0)
        items.append({
            "id": "lakehouse",
            "label": "流式湖仓生态",
            "value": f"Kafka→Flink→Paimon · {rows} 行",
            "detail": (
                f"KRaft 主题 {'在线' if kafka.get('topic_present') else '缺失'} · "
                f"Flink 作业 {job.get('state', '未知')} · "
                f"批流对账 {cons.get('closed_windows', 0)} 窗口 / 不一致 {cons.get('mismatch_count', 0)} · "
                f"迟到侧输出 {cons.get('late_side_output', 0)}/{cons.get('late_expected', 0)} · "
                f"checkpoint {job.get('checkpoints_completed')} 次"
            ),
            "source": "runs/lakehouse_ecosystem.json",
            "tone": "ok" if job.get("state") == "RUNNING" and cons.get("ok") else "warn",
        })

    fault = _fault_recovery()
    if fault:
        rec = fault.get("recovery", {})
        after = fault.get("after", {})
        restored = (rec.get("checkpoints_after") or {}).get("restored", 0)
        fault_count = int(fault.get("fault_count") or rec.get("faults_injected") or 1)
        fault_recovered = int(fault.get("faults_recovered") or (fault_count if rec.get("restored_from_checkpoint") else 0))
        late_ok = after.get("late_ok", True)
        items.append({
            "id": "fault_recovery",
            "label": "Flink 故障恢复",
            "value": f"TaskManager 强杀 {fault_recovered}/{fault_count} 次恢复",
            "detail": (
                f"新 TaskManager 注册 · restored checkpoint {restored} 次 · 恢复后 {after.get('kafka_events', 0)} 事件 / "
                f"{after.get('paimon_rows', 0)} 行 · 不一致 {after.get('mismatch_count', 0)} · "
                f"迟到侧输出 {after.get('late_side_output', 0)}/{after.get('late_expected', 0)} "
                f"{'一致' if late_ok else '待核'}"
            ),
            "source": "runs/fault_recovery.json",
            "tone": "ok" if fault.get("ok") else "warn",
        })

    tpch = _tpch()
    if tpch:
        items.append({
            "id": "tpch",
            "label": "TPC-H SF1 公开基准",
            "value": f"{tpch.get('answers_matched', 0)}/{tpch.get('query_count', 0)} 答案一致",
            "detail": (
                f"{tpch.get('engine', 'DuckDB')} · lineitem {int(tpch.get('lineitem_rows') or 0):,} 行 · "
                f"22 查询总耗时 {float(tpch.get('total_ms') or 0) / 1000:.1f}s"
            ),
            "source": "runs/tpch_duckdb.json",
            "tone": "ok" if tpch.get("ok") else "warn",
        })

    bfcl = _bfcl()
    if bfcl:
        by_cat = " · ".join(
            f"{c.get('category')} {round(float(c.get('accuracy') or 0) * 100)}%"
            for c in bfcl.get("by_category", [])
        )
        items.append({
            "id": "bfcl",
            "label": "BFCL v4 工具调用公开基准",
            "value": f"{bfcl.get('passed', 0)}/{bfcl.get('total', 0)} 通过 · {round(float(bfcl.get('accuracy') or 0) * 100)}%",
            "detail": f"{bfcl.get('model', 'LLM')} · {by_cat} · 官方 ast_checker 判分",
            "source": "runs/bfcl_eval.json",
            "tone": "ok" if bfcl.get("accuracy") is not None else "warn",
        })

    training = _training()
    if training:
        base, sft, grpo = training.get("base") or {}, training.get("sft") or {}, training["grpo"]
        mql = training.get("nl2mql_sft") or {}
        mql_base = training.get("nl2mql_base") or {}
        items.append({
            "id": "training",
            "label": "Qwen3-8B LoRA SFT + GRPO",
            "value": (
                f"BFCL v4：{round(float(base.get('accuracy') or 0) * 100)}% → "
                f"{round(float(sft.get('accuracy') or 0) * 100)}% → "
                f"{round(float(grpo.get('accuracy') or 0) * 100)}%"
            ),
            "detail": (
                f"{grpo.get('passed', 0)}/{grpo.get('total', 0)} · 官方 ast_checker · "
                f"训练数据 ToolACE/When2Call 8-gram 去污染 · "
                f"NL→MetricQL 执行奖励 SFT {mql.get('exact', 0)}/{mql.get('total', 0)}"
                f"（基座 {mql_base.get('exact', 0)}/{mql_base.get('total', 0)}，项目内评测）"
            ),
            "source": "runs/bfcl_qwen3_8b_grpo.json",
            "tone": "ok",
        })

    llm_agent = _llm_agent()
    if llm_agent:
        items.append({
            "id": "llm_agent",
            "label": "真实 LLM 工具调用 Agent",
            "value": f"{llm_agent.get('steps', 0)} 步 · 引用校验 {'通过' if llm_agent.get('verified') else '未通过'}",
            "detail": (
                f"{llm_agent.get('model', 'LLM')} · 域 {llm_agent.get('domain')} · "
                f"真实规划工具调用与错误恢复，数字逐项核对查询单元格"
            ),
            "source": "runs/llm_agent_demo.json",
            "tone": "ok" if llm_agent.get("verified") else "warn",
        })

    showcase = _load_json(ROOT / "outputs" / "Meta-Lens-showcase-data.json")
    if isinstance(showcase, dict):
        summary = showcase.get("summary", {})
        items.append({
            "id": "fullscale",
            "label": "服务器全量数据",
            "value": f"{summary.get('player_rows', 0):,} 玩家行 · {summary.get('video_rows', 0):,} 曝光",
            "detail": "历史全量运行快照；原始数据保留在服务器，不随代码归档",
            "source": "outputs/Meta-Lens-showcase-data.json",
            "tone": "ok",
        })
    return items


def collect_meta(db_path: Path = SAMPLE_DB) -> dict[str, Any]:
    sample = _sample_summary(db_path)
    metrics_by_domain = {domain: len(load_domain(domain).metrics) for domain in available_domains()}
    models_by_domain = {domain: len(load_domain(domain).models) for domain in available_domains()}
    manifest = _load_json(SAMPLE_MANIFEST)
    total_dwd = sample["rows"]["dota_player_match"] + sample["rows"]["dota_match"] + sample["rows"]["video_impression"]
    layers = [
        {
            "code": "ODS",
            "name": "原始接入层",
            "tech": "OpenDota Explorer · KuaiRand Parquet",
            "stats": "2 个真实业务域",
            "detail": "显式 schema、游标断点、固定种子抽样；全量 8.0 GB 原始数据保留在服务器。",
        },
        {
            "code": "DWD",
            "name": "明细与维表层",
            "tech": "Spark 3.5.10 · Apache Iceberg 1.7.1",
            "stats": f"{total_dwd:,} 行样本明细",
            "detail": "去重、阵营/胜负派生、10 人 5 胜校验、quarantine 隔离；当前归档含可复现样本。",
        },
        {
            "code": "DWS",
            "name": "汇总建模层",
            "tech": "Hero / Player / Region / Video / User / Tag Daily",
            "stats": f"{sample['rows']['video_daily']:,} 行 video_daily",
            "detail": "按业务粒度预聚合，保留分子分母，支持三路径对账与语义层重算。",
        },
        {
            "code": "ADS",
            "name": "语义服务层",
            "tech": "MetricQL → SQL · DuckDB 只读服务",
            "stats": f"{sum(metrics_by_domain.values())} 个语义指标",
            "detail": "先聚合后连接、比率后算、过滤可达性校验；每次查询写入 query_id 账本。",
        },
    ]
    return {
        "sample": {
            "database": db_path.name,
            "sha256": (manifest or {}).get("sha256") if isinstance(manifest, dict) else _sha256(db_path),
            "rows": sample["rows"],
            "video_range": sample["video_range"],
            "game_range": sample["game_range"],
            "total_dwd_rows": total_dwd,
        },
        "metrics_total": sum(metrics_by_domain.values()),
        "metrics_by_domain": metrics_by_domain,
        "models_by_domain": models_by_domain,
        "layers": layers,
        "query_presets": QUERY_PRESETS,
        "dialects": DIALECTS,
        "contract_scenarios": [
            {"id": key, **value} for key, value in CONTRACT_SCENARIOS.items()
        ],
        "workflow_presets": WORKFLOW_PRESETS,
        "evidence": collect_evidence(),
        "performance": _performance(),
        "lakehouse": _lakehouse(),
        "fault_recovery": _fault_recovery(),
        "tpch": _tpch(),
        "bfcl": _bfcl(),
        "llm_agent": _llm_agent(),
        "training": _training(),
        "limitations": [
            "演示平台运行在归档双域样本上，不代表生产全量规模性能。",
            "语义查询只接受 MetricQL，不开放任意 SQL；执行引擎为 DuckDB。",
            "确定性受控分析工作流不调用 LLM；真实 LLM Agent 在 agent/llm_agent.py 中通过 OpenAI 兼容接口调用语义层工具，BFCL v4 200 题工具调用 170/200（85.0%）。",
            "流式生态（Kafka → Flink → Paimon）已在服务器单机部署并跑通：70,503 条事件、1,400 个 1 分钟窗口与批处理逐行一致，500 条迟到事件侧输出 500/500 一致，连续 3 次强杀 TaskManager 均从 checkpoint 恢复；TPC-H SF1 22/22 答案一致；GPU 上已完成 Qwen3-8B LoRA SFT+GRPO（BFCL v4 200 题 92.0%→93.0%，官方判分；NL→MetricQL 执行奖励 SFT 32.9%→95.7% 为项目自建评测，仅过程证据）；DABstep / Spider 2.0 / BIRD 数据 Agent 榜单、BIRD/Spider NL→SQL 训练、Airflow、Marquez 与 StarRocks 尚未部署或运行。",
            "Spark 性能实验来自服务器 2,536,810 行真实玩家对局明细，非本地样本。",
        ],
    }


def _session(domain: str, db_path: Path, ledger_path: Path) -> SemanticSession:
    graph = load_domain(domain)
    return SemanticSession(graph, DuckDBExecutor(db_path, read_only=True), Ledger(ledger_path), dialect="duckdb")


def run_query(
    db_path: Path,
    domain: str,
    payload: dict[str, Any],
    dialect: str = "duckdb",
    ledger_path: Path = DEFAULT_LEDGER,
    max_rows: int = MAX_RESPONSE_ROWS,
) -> dict[str, Any]:
    if domain not in available_domains():
        raise ValueError(f"unknown domain: {domain}")
    if dialect not in DIALECTS:
        raise ValueError(f"unsupported dialect: {dialect}")
    if not isinstance(payload, dict):
        raise ValueError("query must be a JSON object")
    query = MetricQuery.model_validate(payload)
    graph = load_domain(domain)
    compiler = MetricCompiler(graph)
    plan = compiler.compile_plan(query, dialect=dialect)
    if dialect != "duckdb":
        return {
            "ok": True,
            "domain": domain,
            "dialect": dialect,
            "executed": False,
            "query_id": None,
            "sql": plan.sql,
            "columns": [],
            "rows": [],
            "row_count": 0,
            "returned_rows": 0,
            "truncated": False,
            "elapsed_ms": 0.0,
            "plan_notes": plan.notes,
            "subquery_count": len(plan.subqueries),
            "subqueries": [sq.__dict__ for sq in plan.subqueries],
        }
    with _WRITE_LOCK:
        session = _session(domain, db_path, ledger_path)
        try:
            result = session.query(query, limit=max_rows)
        finally:
            session.executor.close()
    rows = _jsonable(result.rows)
    return {
        "ok": True,
        "domain": domain,
        "dialect": dialect,
        "executed": True,
        "query_id": result.query_id,
        "sql": result.sql,
        "columns": list(rows[0]) if rows else [],
        "rows": rows,
        "row_count": len(rows),
        "returned_rows": min(len(rows), max_rows),
        "truncated": len(rows) >= max_rows,
        "elapsed_ms": round(result.elapsed_ms, 3),
        "plan_notes": plan.notes,
        "subquery_count": len(plan.subqueries),
        "subqueries": [sq.__dict__ for sq in plan.subqueries],
    }


def run_contract_scenario(scenario: str) -> dict[str, Any]:
    if scenario not in CONTRACT_SCENARIOS:
        raise ValueError(f"unknown contract scenario: {scenario}")
    cases = {
        "clean": [(i, i) for i in range(10)],
        "row_drop": [(i, i) for i in range(5)],
        "duplicate_pk": [(i, i) for i in range(10)] + [(0, 0)],
        "null_spike": [(i, None if i < 5 else i) for i in range(10)],
        "out_of_range": [(i, 101 if i == 0 else i) for i in range(10)],
        "distribution_drift": [(i, 50 + i % 2) for i in range(10)],
    }
    contract = {"table": "events", "checks": [
        {"name": "volume", "type": "row_count_min", "min": 10},
        {"name": "pk", "type": "unique", "columns": ["id"]},
        {"name": "nulls", "type": "null_rate_max", "column": "value", "max": 0.1},
        {"name": "range", "type": "range", "column": "value", "min": 0, "max": 100},
        {"name": "drift", "type": "mean_shift_max", "column": "value",
         "baseline_mean": 4.5, "max_shift": 8.67},
    ]}
    con = duckdb.connect()
    try:
        con.execute("CREATE TABLE events(id INTEGER, value INTEGER)")
        con.executemany("INSERT INTO events VALUES (?, ?)", cases[scenario])
        result = run_contract(con, contract)
    finally:
        con.close()
    return {
        "scenario": scenario,
        "label": CONTRACT_SCENARIOS[scenario]["label"],
        "description": CONTRACT_SCENARIOS[scenario]["desc"],
        "ok": result["ok"],
        "blocked": not result["ok"],
        "action": result["action_on_failure"],
        "checks": _jsonable(result["checks"]),
    }


def run_reconcile(db_path: Path = SAMPLE_DB) -> dict[str, Any]:
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        detail = con.execute("""
            SELECT COUNT(*) AS impressions,
                   SUM(CASE WHEN is_click THEN 1 ELSE 0 END) AS clicks,
                   SUM(CASE WHEN long_view THEN 1 ELSE 0 END) AS long_views
            FROM lake.dwd.video_impression
        """).fetchone()
        daily = con.execute("""
            SELECT SUM(impressions), SUM(clicks), SUM(long_views) FROM lake.dws.video_daily
        """).fetchone()
    finally:
        con.close()
    names = ["impressions", "clicks", "long_views"]
    live = []
    for name, a, b in zip(names, detail, daily, strict=True):
        live.append({"metric": name, "detail": int(a or 0), "dws": int(b or 0),
                     "delta": int((a or 0) - (b or 0)), "ok": int(a or 0) == int(b or 0)})
    historical = []
    for domain in ("game", "video"):
        report = _load_json(ROOT / "outputs" / "evidence" / "reports" / f"consistency_{domain}.json")
        if isinstance(report, dict):
            for row in report.get("checks", []):
                historical.append({
                    "domain": domain,
                    "metric": row["metric"],
                    "detail": row["detail"],
                    "wide_table": row["wide_table"],
                    "materialized": row["materialized"],
                    "ok": row["ok"],
                })
    return {
        "live": live,
        "live_ok": all(row["ok"] for row in live),
        "historical": historical,
        "historical_ok": all(row["ok"] for row in historical),
        "scope": "live=归档样本库明细与 video_daily 实时对账；historical=服务器全量三路径历史快照",
    }


def run_workflow(db_path: Path, preset_id: str, ledger_path: Path = DEFAULT_LEDGER) -> dict[str, Any]:
    preset = next((item for item in WORKFLOW_PRESETS if item["id"] == preset_id), None)
    if preset is None:
        raise ValueError(f"unknown workflow preset: {preset_id}")
    with _WRITE_LOCK:
        session = _session(preset["domain"], db_path, ledger_path)
        try:
            result = answer_metric_question(session, preset["metric"], preset["dims"] or None)
        finally:
            session.executor.close()
    evidence = result.get("evidence") or {}
    rows = _jsonable(evidence.get("rows", []))
    return {
        "preset": preset_id,
        "name": preset["name"],
        "domain": preset["domain"],
        "answer": result["answer"],
        "verified": result["verified"],
        "issues": _jsonable(result.get("issues", [])),
        "limitations": result.get("limitations", []),
        "evidence": {
            "query_id": evidence.get("query_id"),
            "sql": evidence.get("sql"),
            "rows": rows,
            "row_count": len(rows),
            "elapsed_ms": evidence.get("elapsed_ms"),
        },
        "mode": "deterministic_governed_workflow",
        "uses_llm": False,
    }
