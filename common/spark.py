"""Spark 会话工厂：本地模式 + Iceberg Hadoop Catalog（无 HMS，见 docs/decisions）。

所有作业共用同一套配置，保证 catalog/warehouse/序列化一致；参数可用环境变量覆盖。
"""
from __future__ import annotations

import os

from common import paths


def spark_conf(app: str = "meta-lens", master: str | None = None, extra: dict[str, str] | None = None) -> dict[str, str]:
    iceberg_jar = paths.jar("iceberg-spark-runtime-3.5_2.12-*.jar")
    warehouse = str(paths.WAREHOUSE)
    tmp = str(paths.DATA.parent / "spark-tmp")
    import os as _os

    _os.makedirs(tmp, exist_ok=True)
    conf = {
        "spark.master": master or os.environ.get("ML_SPARK_MASTER", "local[48]"),
        "spark.app.name": app,
        "spark.jars": iceberg_jar,
        "spark.local.dir": tmp,
        "spark.driver.extraJavaOptions": f"-Djava.io.tmpdir={tmp}",
        "spark.sql.extensions": "org.apache.iceberg.spark.extensions.IcebergSparkSessionExtensions",
        "spark.sql.catalog.lake": "org.apache.iceberg.spark.SparkCatalog",
        "spark.sql.catalog.lake.type": "hadoop",
        "spark.sql.catalog.lake.warehouse": warehouse,
        "spark.sql.catalog.lake.io-impl": "org.apache.iceberg.hadoop.HadoopFileIO",
        "spark.sql.defaultCatalog": "lake",
        "spark.sql.warehouse.dir": warehouse,
        "spark.sql.shuffle.partitions": os.environ.get("ML_SHUFFLE_PARTITIONS", "64"),
        "spark.sql.adaptive.enabled": "true",
        "spark.sql.adaptive.coalescePartitions.enabled": "true",
        "spark.sql.adaptive.skewJoin.enabled": "true",
        "spark.sql.adaptive.skewJoin.skewedPartitionFactor": "5",
        "spark.sql.adaptive.skewJoin.skewedPartitionThresholdInBytes": "256m",
        "spark.sql.sources.partitionOverwriteMode": "dynamic",
        "spark.serializer": "org.apache.spark.serializer.KryoSerializer",
        "spark.driver.memory": os.environ.get("ML_DRIVER_MEM", "8g"),
        "spark.driver.maxResultSize": "2g",
        "spark.sql.session.timeZone": "UTC",
        "spark.ui.showConsoleProgress": "false",
        "spark.sql.iceberg.handle-timestamp-without-timezone": "true",
        "spark.hadoop.mapreduce.fileoutputcommitter.algorithm.version": "2",
    }
    conf.update(extra or {})
    return conf


def get_spark(app: str = "meta-lens", master: str | None = None, extra: dict[str, str] | None = None):
    from pyspark.sql import SparkSession

    builder = SparkSession.builder
    for k, v in spark_conf(app, master, extra).items():
        builder = builder.config(k, v)
    spark = builder.getOrCreate()
    spark.sparkContext.setLogLevel(os.environ.get("ML_SPARK_LOG", "WARN"))
    return spark


def stop_spark(spark) -> None:
    try:
        spark.stop()
    except Exception:  # noqa: BLE001
        pass
