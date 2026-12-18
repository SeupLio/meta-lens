"""Run-card utilities: every reported number carries code, data and environment provenance."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from common import paths


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def git_commit(root: Path | None = None) -> str:
    root = root or paths.ROOT
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,
                              text=True, timeout=10, check=False).stdout.strip() or "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def environment() -> dict[str, Any]:
    return {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "cpu_count": os.cpu_count(),
        "hostname": platform.node(),
        "executable": sys.executable,
    }


class RunCard:
    """Collect metrics and evidence, then persist an immutable JSON run card."""

    def __init__(self, benchmark: str, tier: str, out_dir: str | Path | None = None) -> None:
        self.benchmark = benchmark
        self.tier = tier
        self.out_dir = Path(out_dir or (paths.RUNS / benchmark))
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.started = time.perf_counter()
        self.data: dict[str, Any] = {
            "schema_version": 1,
            "benchmark": benchmark,
            "tier": tier,
            "status": "running",
            "started_at": utc_now(),
            "commit": git_commit(),
            "environment": environment(),
            "datasets": [],
            "metrics": {},
            "artifacts": [],
            "notes": [],
        }

    def dataset(self, name: str, path: str | Path, rows: int | None = None,
                bytes_size: int | None = None, **extra: Any) -> dict[str, Any]:
        p = Path(path)
        item = {"name": name, "path": str(p), "exists": p.exists(),
                "sha256": file_sha256(p) if p.is_file() else None,
                "rows": rows, "bytes": bytes_size if bytes_size is not None else (p.stat().st_size if p.is_file() else None)}
        item.update(extra)
        self.data["datasets"].append(item)
        return item

    def metric(self, name: str, value: Any, **meta: Any) -> None:
        self.data["metrics"][name] = {"value": value, **meta}

    def artifact(self, path: str | Path) -> None:
        p = Path(path)
        self.data["artifacts"].append({"path": str(p), "sha256": file_sha256(p) if p.is_file() else None})

    def note(self, text: str) -> None:
        self.data["notes"].append(text)

    def finish(self, status: str = "completed", error: str | None = None) -> dict[str, Any]:
        self.data["status"] = status
        self.data["finished_at"] = utc_now()
        self.data["elapsed_seconds"] = round(time.perf_counter() - self.started, 6)
        if error:
            self.data["error"] = error
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        path = self.out_dir / f"{stamp}.json"
        path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        (self.out_dir / "latest.json").write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        return self.data
