"""Impact analysis over a column-lineage graph."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field


@dataclass(frozen=True, order=True)
class ColumnRef:
    table: str
    column: str


@dataclass
class ImpactReport:
    columns: list[ColumnRef] = field(default_factory=list)
    metrics: list[str] = field(default_factory=list)
    dashboards: list[str] = field(default_factory=list)
    qa_templates: list[str] = field(default_factory=list)


class LineageGraph:
    def __init__(self, edges, metric_deps=None, dashboard_deps=None, qa_deps=None):
        self.down = {}
        for src, dst in edges:
            self.down.setdefault(src, set()).add(dst)
        self.metric_deps = metric_deps or {}
        self.dashboard_deps = dashboard_deps or {}
        self.qa_deps = qa_deps or {}

    def impact(self, changed: ColumnRef) -> ImpactReport:
        seen, queue = {changed}, deque([changed])
        while queue:
            for nxt in self.down.get(queue.popleft(), ()):
                if nxt not in seen:
                    seen.add(nxt); queue.append(nxt)
        metrics = sorted(m for m, cols in self.metric_deps.items() if seen & set(cols))
        dashboards = sorted({d for d, ms in self.dashboard_deps.items() if set(ms) & set(metrics)})
        qa = sorted({q for q, ms in self.qa_deps.items() if set(ms) & set(metrics)})
        return ImpactReport(sorted(seen - {changed}), metrics, dashboards, qa)
