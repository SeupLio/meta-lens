"""Verify that every reported number is supported by an executed query cell.

Supports rounding, percentages, percentage points, thousands separators and
万/亿 units. This checks evidence, not natural-language semantics; reports should
use cell references [q:id:row:col] whenever multiple rows contain similar values.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

NUM = r"(?P<num>-?\d{1,3}(?:,\d{3})*(?:\.\d+)?|-?\d+(?:\.\d+)?)\s*(?P<unit>%|pp|万|亿)?"
CITED = re.compile(NUM + r"\s*(?:次|条|个|行|场|人|天)?\s*\[q:(?P<qid>[A-Za-z0-9_\-]+)(?::(?P<row>\d+):(?P<col>[\w]+))?\]")
ANY_NUM = re.compile(NUM)
SKIP = re.compile(r"(19|20)\d{2}[-/年]|\d{1,2}月|\d{1,2}日|第\s*\d+|Top\s*\d+|v?\d+\.\d+\.\d+", re.I)


@dataclass
class Issue:
    text: str
    kind: str
    detail: str = ""


@dataclass
class VerifyResult:
    ok: bool
    checked: int
    issues: list[Issue] = field(default_factory=list)


def _candidates(num: str, unit: str | None) -> list[tuple[float, int]]:
    v = float(num.replace(",", ""))
    dec = len(num.split(".")[1]) if "." in num else 0
    if unit in ("%", "pp"):
        return [(v / 100, dec + 2), (v, dec)]
    if unit == "万":
        return [(v * 1e4, dec)]
    if unit == "亿":
        return [(v * 1e8, dec)]
    return [(v, dec)]


def _close(a: float, b: float, rel_tol: float, decimals: int) -> bool:
    return abs(a - b) <= max(0.5 * 10 ** (-decimals), rel_tol * abs(b))


def verify_report(report_md: str, results: dict[str, list[dict]], rel_tol: float = 0.005) -> VerifyResult:
    issues, spans = [], []
    for m in CITED.finditer(report_md):
        spans.append(m.span())
        qid = m.group("qid")
        if qid not in results:
            issues.append(Issue(m.group(0), "unknown_query", qid)); continue
        rows = results[qid]
        if m.group("row") is not None:
            r, c = int(m.group("row")), m.group("col")
            pool = [rows[r][c]] if r < len(rows) and c in rows[r] else []
        else:
            pool = [v for row in rows for v in row.values() if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if not any(_close(cand, float(v), rel_tol, dec)
                   for cand, dec in _candidates(m.group("num"), m.group("unit")) for v in pool):
            issues.append(Issue(m.group(0), "mismatch", f"not found in {qid}"))
    for m in ANY_NUM.finditer(report_md):
        if any(s <= m.start() < e for s, e in spans):
            continue
        ctx = report_md[max(0, m.start() - 6):m.end() + 2]
        if SKIP.search(ctx) or float(m.group("num").replace(",", "")) in (0, 1):
            continue
        issues.append(Issue(m.group(0), "uncited"))
    return VerifyResult(not issues, len(spans), issues)
