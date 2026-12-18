"""Create a deterministic SHA-256 manifest for reproducible source snapshots."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "runs" / "code_manifest.json"
EXCLUDED_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", ".workbuddy-ai", "data", "outputs", "runs", "reports"}
SUFFIXES = {".py", ".toml", ".yml", ".yaml", ".sh", ".sql", ".md"}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> dict:
    files = sorted(
        path for path in ROOT.rglob("*")
        if path.is_file() and path.suffix in SUFFIXES
        and not any(part in EXCLUDED_DIRS for part in path.relative_to(ROOT).parts)
    )
    records = [{"path": path.relative_to(ROOT).as_posix(), "sha256": digest(path)} for path in files]
    payload = json.dumps(records, ensure_ascii=False, separators=(",", ":")).encode()
    report = {
        "algorithm": "sha256",
        "file_count": len(records),
        "tree_sha256": hashlib.sha256(payload).hexdigest(),
        "files": records,
        "note": "Source snapshot identity; generated data and run artifacts are excluded.",
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"file_count": len(records), "tree_sha256": report["tree_sha256"], "path": str(OUT)}


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False, indent=2))
