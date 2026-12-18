"""指标平台：为每个指标生成卡片 JSON + 文档站（单文件 HTML）+ summary.json。

summary.json 供阶段门检查（game.card_count >= 30、video.card_count >= 20、incomplete_cards == 0）。
"""
from __future__ import annotations

import html
import json
from pathlib import Path

from common import paths
from metric_platform.cards import build_card, canonical_query
from semantic.compiler import MetricCompiler
from semantic.loader import available_domains, load_domain

OUT = Path(__file__).resolve().parent / "build"


def build_domain(domain: str) -> dict:
    g = load_domain(domain)
    comp = MetricCompiler(g)
    cards = []
    for name in g.metrics:
        c = build_card(g, name)
        try:
            q = canonical_query(g, name)
            from semantic.schema import MetricQuery

            c["sql"] = comp.compile(MetricQuery.model_validate(q), dialect="duckdb")
        except Exception as e:  # noqa: BLE001
            c["sql"] = f"-- 无法生成：{e}"
        cards.append(c)
    d = OUT / "cards" / domain
    d.mkdir(parents=True, exist_ok=True)
    for c in cards:
        (d / f"{c['name']}.json").write_text(json.dumps(c, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"cards": cards, "dir": str(d)}


def render_site(all_cards: dict[str, list[dict]]) -> Path:
    rows = []
    for domain, cards in all_cards.items():
        for c in cards:
            rows.append(f"""
        <tr class="{'incomplete' if not c['complete'] else ''}">
          <td><code>{html.escape(c['name'])}</code></td>
          <td>{html.escape(domain)}</td>
          <td>{html.escape(c['type'])}</td>
          <td>{html.escape(c['owner'] or '-')}</td>
          <td>{html.escape((c['description'] or '')[:80])}</td>
          <td>{'✅' if c['complete'] else '⚠️ ' + ','.join(c['missing'])}</td>
        </tr>""")
    cards_html = "".join(rows)
    detail = []
    for domain, cards in all_cards.items():
        for c in cards:
            up = c["upstream"]
            detail.append(f"""
      <details id="{html.escape(c['name'])}">
        <summary><b>{html.escape(c['name'])}</b> — {html.escape(c['description'] or '')}</summary>
        <p><b>口径</b>：{html.escape(c['definition'])}</p>
        <p><b>负责人</b>：{html.escape(c['owner'] or '-')}　<b>格式</b>：{c['format']}　<b>等级</b>：{c['tier']}</p>
        <p><b>上游表</b>：{html.escape(', '.join(up['tables']) or '-')}</p>
        <p><b>上游列</b>：{html.escape(', '.join(up['columns'][:12]) or '-')}</p>
        <p><b>质量规则</b>：{html.escape('; '.join(r['rule'] for r in c['quality']) or '-')}</p>
        <pre>{html.escape(c.get('sql', ''))}</pre>
      </details>""")
    page = f"""<!doctype html>
<html lang="zh"><head><meta charset="utf-8"><title>Meta-Lens 指标平台</title>
<style>
 body{{font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;margin:32px;color:#1f2328;background:#fff}}
 h1{{font-size:22px}} table{{border-collapse:collapse;width:100%;font-size:13px}}
 th,td{{border-bottom:1px solid #e5e7eb;padding:6px 8px;text-align:left;vertical-align:top}}
 th{{background:#f6f8fa;position:sticky;top:0}} code{{background:#f3f4f6;padding:1px 4px;border-radius:3px}}
 tr.incomplete{{background:#fff8e1}} details{{margin:8px 0;padding:8px 12px;border:1px solid #e5e7eb;border-radius:6px}}
 pre{{background:#0d1117;color:#c9d1d9;padding:10px;border-radius:6px;overflow:auto;font-size:12px}}
 .meta{{color:#57606a;font-size:12px}}
</style></head><body>
<h1>Meta-Lens 指标平台</h1>
<p class="meta">每个指标一张卡：口径、上游、质量规则、可执行 SQL。共 {sum(len(v) for v in all_cards.values())} 个指标。</p>
<table><thead><tr><th>指标</th><th>领域</th><th>类型</th><th>负责人</th><th>描述</th><th>完整性</th></tr></thead>
<tbody>{cards_html}</tbody></table>
<h2>指标卡详情</h2>
{''.join(detail)}
</body></html>"""
    p = OUT / "index.html"
    p.write_text(page, encoding="utf-8")
    return p


def build_all() -> dict:
    all_cards = {}
    summary: dict = {}
    for domain in available_domains():
        res = build_domain(domain)
        all_cards[domain] = res["cards"]
        incomplete = [c["name"] for c in res["cards"] if not c["complete"]]
        summary[domain] = {"card_count": len(res["cards"]), "incomplete": incomplete,
                           "dir": res["dir"]}
    site = render_site(all_cards)
    summary["incomplete_cards"] = sum(len(v["incomplete"]) for v in summary.values() if isinstance(v, dict))
    summary["total_cards"] = sum(v["card_count"] for k, v in summary.items() if isinstance(v, dict))
    summary["site"] = str(site)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


if __name__ == "__main__":
    print(json.dumps(build_all(), ensure_ascii=False, indent=2))
