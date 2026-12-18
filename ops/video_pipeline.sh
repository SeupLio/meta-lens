#!/bin/bash
# 视频域流水线：ODS → DWD → DWS。参数：抽样比例（默认 1%）
set -x
cd /mnt/data_disk_2/lipeishuo/meta-lens
source infra/env.sh
export ML_SPARK_MASTER=local[24]
FRAC=${1:-0.01}
.venv/bin/python -m jobs.spark.ods_video --sample-fraction "$FRAC"
.venv/bin/python -m jobs.spark.dwd_video
.venv/bin/python -m jobs.spark.dws_video
