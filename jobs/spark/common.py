"""Spark 作业公共工具：建库建表、幂等写入、行数对账。"""
from __future__ import annotations

import json
import pathlib
from typing import Iterable

from pyspark.sql import DataFrame, SparkSession


def ensure_db(spark: SparkSession, *names: str) -> None:
    for n in names:
        spark.sql(f"CREATE NAMESPACE IF NOT EXISTS lake.{n}")


def table_exists(spark: SparkSession, table: str) -> bool:
    return spark.catalog.tableExists(table)


def write_partitioned(df: DataFrame, table: str, mode: str = "overwrite") -> None:
    """按分区幂等写入（同一分区重跑不会重复）。"""
    w = df.writeTo(table)
    if mode == "overwrite":
        w.overwritePartitions()
    else:
        w.append()


def count(spark: SparkSession, table: str, where: str | None = None) -> int:
    sql = f"SELECT COUNT(*) AS c FROM {table}" + (f" WHERE {where}" if where else "")
    return int(spark.sql(sql).collect()[0]["c"])


def reconcile(spark: SparkSession, pairs: Iterable[tuple[str, str, str]], out: pathlib.Path) -> dict:
    """行数守恒对账：[(名称, 上游 SQL, 下游 SQL)]，两边计数必须相等。"""
    res = {}
    ok = True
    for name, up_sql, down_sql in pairs:
        up = int(spark.sql(up_sql).collect()[0][0])
        down = int(spark.sql(down_sql).collect()[0][0])
        good = up == down
        ok = ok and good
        res[name] = {"upstream": up, "downstream": down, "ok": good}
    res["_all_ok"] = ok
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    return res
