"""实验结果溯源：写入 experiments/ 的所有结果 JSON 都走这里。

gate.py 的 provenance 检查依赖这些字段（git_commit / seed / config_hash / created_at / command）。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
import subprocess
import sys
from typing import Any


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True, check=True,
                              cwd=pathlib.Path(__file__).resolve().parents[1]).stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def git_commit() -> str:
    return _git("rev-parse", "HEAD") or "0" * 40


def is_dirty() -> bool:
    return bool(_git("status", "--porcelain", "--untracked-files=no"))


def write_result(path: str | pathlib.Path, metrics: dict[str, Any], config: dict[str, Any], seed: int,
                 extra: dict[str, Any] | None = None, allow_dirty: bool = True) -> pathlib.Path:
    dirty = is_dirty()
    if dirty and not allow_dirty:
        raise RuntimeError("工作区有未提交的改动：请先 commit，再运行会产出正式结果的实验")
    cfg = json.dumps(config, sort_keys=True, ensure_ascii=False)
    payload = {
        **metrics,
        "config": config,
        "provenance": {
            "git_commit": git_commit(),
            "dirty": dirty,
            "seed": seed,
            "config_hash": hashlib.sha256(cfg.encode()).hexdigest()[:16],
            "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "command": " ".join(sys.argv),
            **(extra or {}),
        },
    }
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return p
