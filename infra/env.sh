# Meta-Lens 运行环境（source 之后可用 spark-submit / flink / kafka / ml）
# 单机无 root 部署：所有组件解压在 $ML_TOOLS 下，用 profile 分组启停。
export ML_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export ML_TOOLS="${ML_TOOLS:-/mnt/data_disk_2/lipeishuo/tools}"
export JAVA_HOME="$ML_TOOLS/jdk-17"
export SPARK_HOME="$ML_TOOLS/spark-3.5.10-bin-hadoop3"
export FLINK_HOME="$ML_TOOLS/flink-1.20.6"
export KAFKA_HOME="$ML_TOOLS/kafka_2.13-3.9.1"
export ML_JARS="$ML_TOOLS/jars"
export PATH="$JAVA_HOME/bin:$SPARK_HOME/bin:$FLINK_HOME/bin:$KAFKA_HOME/bin:$PATH"

export ML_DATA="${ML_DATA:-$ML_ROOT/data}"
export ML_WAREHOUSE="${ML_WAREHOUSE:-$ML_DATA/warehouse}"
export ML_DB="${ML_DB:-$ML_DATA/db}"
export PYTHONPATH="$ML_ROOT:${PYTHONPATH:-}"

# 根分区已满（/ 只剩几百 MB），所有临时目录必须放到数据盘
export ML_TMP="${ML_TMP:-/mnt/data_disk_2/lipeishuo/tmp/meta-lens}"
mkdir -p "$ML_TMP"
export TMPDIR="$ML_TMP"
export SPARK_LOCAL_DIRS="$ML_TMP/spark"
export _JAVA_OPTIONS="-Xmx48g -Djava.io.tmpdir=$ML_TMP"

# Iceberg / Paimon runtime
export ICEBERG_JAR="$ML_JARS/iceberg-spark-runtime-3.5_2.12-1.7.1.jar"
export PAIMON_JAR="$ML_JARS/paimon-flink-1.20-0.9.0.jar"

# Spark 本地模式默认参数（单机 256 核 / 500G 内存，按需覆盖）
export SPARK_LOCAL_IP=127.0.0.1
export PYSPARK_PYTHON="${PYSPARK_PYTHON:-$ML_ROOT/.venv/bin/python}"

ml_python() { "$ML_ROOT/.venv/bin/python" "$@"; }
