"""Squeeze/PSqueeze RCA adapter with explicitly supplied fault windows.

Input is a long CSV (``timestamp`` plus KPI columns) or a CSV/JSON case
manifest. Every case needs a fault window from a manifest/ground-truth field
or an explicit ``--change-point START,END``. The window is never optimized or
inferred from predictions. The baseline is the immediately preceding window
of equal length. Per-KPI Adtributor and combination-search results are merged
into a deterministic root-cause set. With no categorical columns, KPI names
form a synthetic ``kpi`` dimension. Without labels the run is explicitly
marked unscored; missing truth for a requested score is an error.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from analysis.rca.adtributor import adtributor, combo_search
from bench.common import RunCard


def _read_table(path: Path) -> pd.DataFrame:
    if not path.is_file():
        raise ValueError(f"file does not exist: {path}")
    if path.suffix.lower() == ".json":
        return pd.read_json(path)
    return pd.read_csv(path)


def _resolve(base: Path, value: str | Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else base / path


def _case_list(data: str | Path, change_point: str | None, dims: list[str] | None) -> list[dict]:
    path = Path(data)
    if path.suffix.lower() == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        cases = payload.get("cases", []) if isinstance(payload, dict) else payload
        if not isinstance(cases, list) or not cases or not all(isinstance(c, dict) for c in cases):
            raise ValueError("manifest JSON must be a non-empty list of cases or {'cases': [...]}")
    elif path.suffix.lower() == ".csv":
        table = pd.read_csv(path)
        is_long = any(str(c).strip().lower() in {"timestamp", "time", "datetime", "date", "ts"} for c in table.columns)
        if "data" not in table.columns or is_long:
            return [{"id": path.stem, "data": str(path), "change_point": change_point, "dims": dims}]
        cases = table.to_dict("records")
    else:
        return [{"id": path.stem, "data": str(path), "change_point": change_point, "dims": dims}]
    for index, case in enumerate(cases):
        if not case.get("data"):
            raise ValueError(f"manifest case {index} is missing data")
        case["data"] = str(_resolve(path.parent, case["data"]))
        case.setdefault("id", f"case_{index}")
        if case.get("change_point"):
            case["change_point_source"] = "manifest"
        elif change_point:
            case["change_point"] = change_point
            case["change_point_source"] = "explicit"
        if not case.get("dims") and dims:
            case["dims"] = dims
    return cases


def _parse_window(value: str | list | dict | None, times: pd.Series,
                  source: str = "explicit") -> tuple[int, int, str]:
    if value is None or value == "":
        raise ValueError("missing change point: provide --change-point or an annotated/manifest change_point")
    if isinstance(value, dict):
        source = "annotation"
        value = [value.get("start"), value.get("end")]
    if isinstance(value, str):
        parts = [p.strip() for p in value.split(",")]
        if len(parts) != 2:
            raise ValueError("change point must be START,END (inclusive timestamps or zero-based positions)")
    elif isinstance(value, (list, tuple)) and len(value) == 2:
        parts = list(value)
    else:
        raise ValueError("change point must be START,END")
    try:
        positions = [int(p) for p in parts]
        mode = "position"
    except (TypeError, ValueError):
        stamps = pd.to_datetime(parts, errors="raise")
        if stamps.isna().any():
            raise ValueError("invalid change-point timestamps")
        positions = [int(times.searchsorted(stamp, side="left")) for stamp in stamps]
        if any(i >= len(times) or times.iloc[i] != stamp for i, stamp in zip(positions, stamps)):
            raise ValueError("change-point timestamps must exist in the data")
        mode = "timestamp"
    start, end = positions
    if start < 0 or end < start or end >= len(times):
        raise ValueError(f"fault window [{start}, {end}] is outside the series")
    length = end - start + 1
    if start < length:
        raise ValueError("fault window needs an immediately preceding baseline of equal length")
    return start, end, f"{source}:{mode}"


def _dims(value: list[str] | str | None, columns: list[str]) -> list[str]:
    if value is None:
        return list(columns)
    dims = value if isinstance(value, list) else [d.strip() for d in str(value).split(";") if d.strip()]
    if not dims or len(set(dims)) != len(dims):
        raise ValueError("dims must be non-empty and unique")
    missing = set(dims) - set(columns)
    if missing:
        raise ValueError(f"dimension columns are missing: {sorted(missing)}")
    return dims


def _canonical_causes(causes: list[tuple[dict, float]]) -> list[dict]:
    elements = sorted({f"{dim}={element}" for cause, _ in causes for dim, element in cause.items()})
    return [{"root_cause": element, "dimension": element.split("=", 1)[0],
             "value": element.split("=", 1)[1]} for element in elements]


def localize(frame: pd.DataFrame, change_point: str | list | dict | None,
             dims: list[str] | None = None, window_source: str = "explicit") -> dict:
    """Localize one case using only the supplied inclusive fault window."""
    if frame.empty:
        raise ValueError("case data is empty")
    frame = frame.copy()
    frame.columns = [str(c).strip() for c in frame.columns]
    time_col = next((c for c in frame.columns if c.lower() in {"timestamp", "time", "datetime", "date", "ts"}), None)
    if time_col is None:
        raise ValueError("data requires a timestamp column")
    frame[time_col] = pd.to_datetime(frame[time_col], errors="raise")
    if frame[time_col].isna().any() or frame[time_col].duplicated().any():
        raise ValueError("timestamps must be valid and unique")
    frame = frame.sort_values(time_col).reset_index(drop=True)
    kpis = [c for c in frame.columns if c != time_col]
    if not kpis:
        raise ValueError("data requires at least one KPI column")
    categorical = [c for c in kpis if not pd.to_numeric(frame[c], errors="coerce").notna().all()]
    if dims is None:
        dims = categorical
    else:
        dims = _dims(dims, kpis)
    measures = [c for c in kpis if c not in dims and c not in categorical]
    if not measures:
        raise ValueError("at least one non-dimension numeric KPI measure is required")
    frame[measures] = frame[measures].apply(pd.to_numeric, errors="raise")
    values = frame[measures].to_numpy(dtype=float)
    if not np.isfinite(values).all():
        raise ValueError("KPI values must be finite")
    # A purely numeric wide table has no categorical dimensions: KPI names
    # become the elements of an explicit synthetic dimension.
    implicit_kpi = not dims
    if implicit_kpi:
        dims = ["kpi"]
    start, end, window_source = _parse_window(change_point, frame[time_col], window_source)
    length = end - start + 1
    base = frame.iloc[start - length:start]
    cur = frame.iloc[start:end + 1]

    # Aggregate each KPI separately to avoid cancellation across different KPIs.
    records = []
    for kpi in measures:
        if implicit_kpi:
            grouped_base = pd.Series({kpi: float(base[kpi].sum())})
            grouped_cur = pd.Series({kpi: float(cur[kpi].sum())})
            grouped_base.index = pd.Index([kpi], name="kpi")
            grouped_cur.index = pd.Index([kpi], name="kpi")
        else:
            grouped_base = base.groupby(dims, sort=True, dropna=False)[kpi].sum()
            grouped_cur = cur.groupby(dims, sort=True, dropna=False)[kpi].sum()
        index = grouped_base.index.union(grouped_cur.index, sort=True)
        row = pd.DataFrame(index=index)
        for dim in dims:
            row[dim] = index.get_level_values(dim).astype(str)
        row["base"] = grouped_base.reindex(index).fillna(0.0).to_numpy()
        row["cur"] = grouped_cur.reindex(index).fillna(0.0).to_numpy()
        row["kpi"] = kpi
        records.append(row.reset_index(drop=True))
    aggregated = pd.concat(records, ignore_index=True)
    causes: list[tuple[dict, float]] = []
    for _, group in aggregated.groupby("kpi", sort=True):
        for cause in adtributor(group, dims, k=3):
            causes.extend(({cause.dimension: element}, float(cause.explanatory_power)) for element in cause.elements)
        causes.extend((cause, float(score)) for cause, score in combo_search(group, dims, max_order=2, top=5) if score > 0)
    return {
        "change_point": {"start": str(frame[time_col].iloc[start]), "end": str(frame[time_col].iloc[end]),
                         "start_index": start, "end_index": end, "source": window_source,
                         "baseline_start": str(frame[time_col].iloc[start - length]),
                         "baseline_end": str(frame[time_col].iloc[start - 1])},
        "dims": dims,
        "root_causes": _canonical_causes(causes),
    }


def _load_truth(labels: str | Path, cases: list[dict]) -> tuple[dict[str, set[str]], dict[str, object]]:
    path = Path(labels)
    if not path.is_file():
        raise ValueError(f"labels file does not exist: {path}")
    if path.suffix.lower() == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and "cases" in payload:
            payload = payload["cases"]
        if isinstance(payload, dict) and any(k in payload for k in ("root_causes", "root_cause", "label")):
            if len(cases) != 1:
                raise ValueError("single-case label objects require exactly one input case")
            value = payload.get("root_causes", payload.get("root_cause", payload.get("label")))
            truth = {str(cases[0]["id"]): value}
            windows = {str(cases[0]["id"]): payload["change_point"]} if payload.get("change_point") else {}
        elif isinstance(payload, dict):
            truth = {str(key): value for key, value in payload.items()}
            windows = {}
        elif isinstance(payload, list) and len(cases) == 1 and all(isinstance(v, str) for v in payload):
            truth = {str(cases[0]["id"]): payload}
            windows = {}
        elif isinstance(payload, list):
            truth, windows = {}, {}
            for row in payload:
                if not isinstance(row, dict) or "case_id" not in row:
                    raise ValueError("JSON label cases require case_id")
                case_id = str(row["case_id"])
                if case_id in truth:
                    raise ValueError(f"duplicate label case_id: {case_id}")
                truth[case_id] = row.get("root_causes", row.get("root_cause", row.get("label")))
                if row.get("change_point") is not None:
                    windows[case_id] = row["change_point"]
        else:
            raise ValueError("labels JSON must be a case mapping, list, or {'cases': [...]}")
    else:
        frame = pd.read_csv(path, keep_default_na=False)
        if "case_id" not in frame.columns:
            if len(cases) != 1:
                raise ValueError("multi-case label CSV requires case_id")
            frame.insert(0, "case_id", cases[0]["id"])
        truth, windows = {}, {}
        for row in frame.to_dict("records"):
            case_id = str(row["case_id"])
            if case_id in truth:
                raise ValueError(f"duplicate label case_id: {case_id}")
            value = row.get("root_causes", row.get("root_cause", row.get("label")))
            if isinstance(value, str) and value.strip().startswith("["):
                value = json.loads(value)
            truth[case_id] = value
            if row.get("change_point"):
                windows[case_id] = row["change_point"]
    normalized: dict[str, set[str]] = {}
    for case_id, value in truth.items():
        if value is None or value == "":
            raise ValueError(f"missing root-cause truth for case {case_id}")
        if isinstance(value, str):
            value = [part.strip() for part in value.split(";") if part.strip()]
        if not isinstance(value, list) or not all(isinstance(v, str) and "=" in v for v in value):
            raise ValueError(f"root causes for {case_id} must be strings in dimension=element form")
        normalized[case_id] = {v.strip() for v in value}
    return normalized, windows


def _set_f1(predicted: set[str], truth: set[str]) -> float:
    if not predicted and not truth:
        return 1.0
    precision = len(predicted & truth) / len(predicted) if predicted else 0.0
    recall = len(predicted & truth) / len(truth) if truth else 0.0
    return 2 * precision * recall / (precision + recall) if precision + recall else 0.0


def evaluate(data: str | Path, change_point: str | None = None, dims: list[str] | None = None,
             labels: str | Path | None = None, out_dir: str | Path | None = None) -> dict:
    card = RunCard("squeeze_psqueeze", "T2", out_dir)
    card.dataset("data", data)
    if labels is not None:
        card.dataset("labels", labels)
    try:
        cases = _case_list(data, change_point, dims)
        truth, annotated_windows = _load_truth(labels, cases) if labels is not None else ({}, {})
        if labels is not None:
            missing = {str(c["id"]) for c in cases} - set(truth)
            if missing:
                raise ValueError(f"labels requested but root-cause truth is missing for cases: {sorted(missing)}")
        results = []
        for case in cases:
            case_id = str(case["id"])
            path = Path(case["data"])
            card.dataset(case_id, path)
            frame = _read_table(path)
            window = case.get("change_point") or annotated_windows.get(case_id)
            if not window:
                raise ValueError(f"case {case_id} has no annotated or explicit change point; refusing to infer an optimal window")
            started = time.perf_counter()
            origin = "annotation" if case_id in annotated_windows and not case.get("change_point") else case.get("change_point_source", "explicit")
            result = localize(frame, window, case.get("dims"), origin)
            result["localization_ms"] = (time.perf_counter() - started) * 1000
            result["case_id"] = case_id
            if labels is not None:
                predicted = {item["root_cause"] for item in result["root_causes"]}
                result["scored"] = True
                result["root_cause_f1"] = _set_f1(predicted, truth[case_id])
                result["truth"] = sorted(truth[case_id])
                card.metric(f"root_cause_f1__{case_id}", result["root_cause_f1"])
            else:
                result["scored"] = False
            results.append(result)
        scored = labels is not None
        if scored:
            card.metric("root_cause_f1", float(np.mean([r["root_cause_f1"] for r in results])), aggregation="macro over cases")
        card.metric("scored", scored)
        card.metric("cases", len(results))
        card.metric("localization_ms", float(sum(r["localization_ms"] for r in results)))
        card.note("Fault windows come only from annotations or explicit change_point; baseline is the preceding equal-length window.")
        card.note("Root-cause set F1 is element-level over dimension=value; macro-averaged across cases.")
        card.note("Local Squeeze/PSqueeze adapter execution; not an official benchmark run or leaderboard submission.")
        if not scored:
            card.note("UNSCORED: no root-cause labels supplied; only localization results are reported.")
        artifact = card.out_dir / "localization.json"
        artifact.write_text(json.dumps({"scored": scored, "cases": results}, ensure_ascii=False, indent=2), encoding="utf-8")
        card.artifact(artifact)
        return card.finish()
    except Exception as exc:
        card.finish(status="failed", error=str(exc))
        raise


def main(argv: list[str] | None = None) -> dict:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True, help="long KPI CSV or CSV/JSON case manifest")
    parser.add_argument("--change-point", help="inclusive START,END timestamps or zero-based positions")
    parser.add_argument("--dims", help="semicolon-separated dimensions (default: infer categorical columns; numeric-only tables use KPI names)")
    parser.add_argument("--labels", type=Path, help="optional root-cause truth (and optionally change_point) CSV/JSON")
    parser.add_argument("--out", type=Path, help="RunCard output directory")
    args = parser.parse_args(argv)
    dims = [d.strip() for d in args.dims.split(";") if d.strip()] if args.dims else None
    return evaluate(args.data, args.change_point, dims, args.labels, args.out)


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False, indent=2))
