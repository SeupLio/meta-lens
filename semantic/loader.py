"""语义模型加载：semantic/models/*.yml → SemanticGraph。"""
from __future__ import annotations

import pathlib

import yaml

from .schema import Metric, SemanticGraph, SemanticModel

MODELS_DIR = pathlib.Path(__file__).resolve().parent / "models"


def load_graph(path: str | pathlib.Path) -> SemanticGraph:
    p = pathlib.Path(path)
    raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    models = [SemanticModel.model_validate(x) for x in raw.get("semantic_models", [])]
    metrics = [Metric.model_validate(x) for x in raw.get("metrics", [])]
    domain = raw.get("domain") or p.stem
    g = SemanticGraph(models, metrics, domain=domain, shared=raw.get("shared_dimensions", []))
    _validate(g)
    return g


def _validate(g: SemanticGraph) -> None:
    # 1) 指标依赖必须存在且无环（先查环，避免 measure_refs 递归爆栈）
    for name, m in g.metrics.items():
        for dep in m.depends_on():
            if not g.has_metric(dep):
                raise ValueError(f"指标 {name} 依赖不存在的指标 {dep}")
    for name in g.metrics:
        _detect_cycle(g, name, ())
    # 2) 度量引用必须存在
    for name, m in g.metrics.items():
        for ref in m.measure_refs(g):
            model, meas = ref.split(".")
            g.model(model).measure(meas)
    # 3) 维度表达式引用的列不必校验（列级血缘模块负责）


def _detect_cycle(g: SemanticGraph, name: str, stack: tuple[str, ...]) -> None:
    if name in stack:
        raise ValueError(f"指标循环依赖：{' -> '.join(stack + (name,))}")
    for dep in g.metric(name).depends_on():
        _detect_cycle(g, dep, stack + (name,))


def load_domain(domain: str) -> SemanticGraph:
    return load_graph(MODELS_DIR / f"{domain}.yml")


def available_domains() -> list[str]:
    return sorted(p.stem for p in MODELS_DIR.glob("*.yml"))
