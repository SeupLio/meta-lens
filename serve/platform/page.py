"""Self-contained frontend for the Meta-Lens demo platform (no CDN, no build step)."""
from __future__ import annotations

PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Meta-Lens · 数据仓库工作台</title>
<style>
:root{
  --bg:#f2f4ef; --surface:#ffffff; --surface-2:#f8faf7; --ink:#0d1a17; --muted:#5d6d68;
  --line:#dce3dc; --line-2:#c7d1c9; --brand:#0f766e; --brand-dark:#0a4f49; --brand-soft:#e2f2ee;
  --accent:#c2410c; --accent-soft:#ffedd5; --nav:#0b1f1c; --nav-2:#102a25; --nav-ink:#eaf3f0;
  --nav-muted:#8fa7a1; --ok:#067647; --ok-soft:#dcfae6; --warn:#b54708; --warn-soft:#fef0c7;
  --bad:#b42318; --bad-soft:#fee4e2; --mono:"Cascadia Code","SFMono-Regular",Consolas,"Liberation Mono",monospace;
  --sans:"Manrope","Segoe UI","PingFang SC","Microsoft YaHei",system-ui,sans-serif;
  --shadow:0 1px 2px rgba(13,26,23,.04),0 10px 30px rgba(13,26,23,.05);
}
*{box-sizing:border-box;margin:0;padding:0}
html{scroll-behavior:smooth}
body{background:var(--bg);color:var(--ink);font-family:var(--sans);font-size:14px;line-height:1.6;-webkit-font-smoothing:antialiased}
button,textarea,select{font:inherit}
button{cursor:pointer}
.app{display:grid;grid-template-columns:252px minmax(0,1fr);min-height:100vh}
.sidebar{position:sticky;top:0;height:100vh;background:var(--nav);color:var(--nav-ink);display:flex;flex-direction:column;padding:22px 16px 16px;overflow-y:auto}
.brand{display:flex;gap:11px;align-items:center;padding:2px 8px 22px}
.brand-mark{width:34px;height:34px;border-radius:9px;background:linear-gradient(145deg,#1ba394,#0b5f58);display:grid;place-items:center;box-shadow:inset 0 0 0 1px rgba(255,255,255,.15)}
.brand-mark svg{width:19px;height:19px}
.brand-name{font-size:17px;font-weight:800;letter-spacing:-.02em}
.brand-sub{font-family:var(--mono);font-size:9.5px;letter-spacing:.12em;color:var(--nav-muted);text-transform:uppercase}
.nav-label{font-family:var(--mono);font-size:9.5px;letter-spacing:.14em;color:var(--nav-muted);padding:8px 10px 8px;text-transform:uppercase}
.nav{display:flex;flex-direction:column;gap:3px}
.nav-item{display:flex;align-items:center;gap:10px;width:100%;text-align:left;background:transparent;border:0;color:var(--nav-muted);padding:9px 10px;border-radius:9px;font-size:13px;transition:.16s}
.nav-item .num{font-family:var(--mono);font-size:10px;width:18px;opacity:.65}
.nav-item svg{width:15px;height:15px;flex:none;opacity:.8}
.nav-item:hover{background:rgba(255,255,255,.055);color:var(--nav-ink)}
.nav-item.active{background:rgba(27,163,148,.16);color:#d9fff8;box-shadow:inset 2px 0 0 #2dd4bf}
.nav-item.active svg{opacity:1;color:#5eead4}
.sidebar-foot{margin-top:auto;padding-top:18px}
.status-card{border:1px solid rgba(255,255,255,.09);background:rgba(255,255,255,.035);border-radius:11px;padding:12px}
.status-line{display:flex;align-items:center;gap:7px;font-size:12px;font-weight:650}
.dot{width:7px;height:7px;border-radius:50%;background:#34d399;box-shadow:0 0 0 4px rgba(52,211,153,.12)}
.status-sub{font-size:11px;color:var(--nav-muted);margin-top:5px;line-height:1.5}
.status-code{font-family:var(--mono);font-size:9.5px;color:#6f8f88;margin-top:8px;word-break:break-all}
.main{min-width:0}
.topbar{position:sticky;top:0;z-index:30;display:flex;align-items:center;justify-content:space-between;gap:18px;padding:14px 36px;background:rgba(242,244,239,.88);backdrop-filter:blur(14px);border-bottom:1px solid rgba(220,227,220,.8)}
.crumb{display:flex;align-items:center;gap:9px;font-size:12px;color:var(--muted)}
.crumb b{color:var(--ink);font-weight:650}
.top-chips{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.chip{font-family:var(--mono);font-size:10.5px;padding:4px 9px;border-radius:999px;border:1px solid var(--line-2);background:rgba(255,255,255,.6);color:var(--muted)}
.chip.good{color:var(--brand-dark);border-color:#a7d9cf;background:var(--brand-soft)}
.content{max-width:1360px;margin:0 auto;padding:30px 36px 64px}
.view{display:none}
.view.active{display:block;animation:fade .22s ease}
@keyframes fade{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
.eyebrow{font-family:var(--mono);font-size:10.5px;letter-spacing:.14em;color:var(--brand);text-transform:uppercase;margin-bottom:10px;display:flex;align-items:center;gap:8px}
.eyebrow::before{content:"";width:18px;height:1px;background:var(--brand)}
h1{font-size:clamp(32px,3.4vw,48px);line-height:1.13;letter-spacing:-.04em;font-weight:800;max-width:720px}
h2{font-size:clamp(24px,2.2vw,32px);line-height:1.2;letter-spacing:-.03em;font-weight:780}
h3{font-size:15px;font-weight:700;letter-spacing:-.01em}
.lead{font-size:15.5px;color:var(--muted);max-width:690px;margin-top:14px;line-height:1.75}
.hero{display:grid;grid-template-columns:minmax(0,1.18fr) minmax(360px,.82fr);gap:42px;align-items:center;padding:16px 0 32px}
.hero-actions{display:flex;gap:10px;margin-top:24px;flex-wrap:wrap}
.btn{display:inline-flex;align-items:center;gap:7px;border:1px solid var(--line-2);background:var(--surface);color:var(--ink);padding:9px 15px;border-radius:9px;font-size:13px;font-weight:650;transition:.15s}
.btn:hover{border-color:var(--brand);color:var(--brand-dark);transform:translateY(-1px)}
.btn.primary{background:var(--brand);border-color:var(--brand);color:#fff;box-shadow:0 4px 14px rgba(15,118,110,.22)}
.btn.primary:hover{background:var(--brand-dark);color:#fff}
.btn.ghost{background:transparent}
.btn.small{padding:6px 11px;font-size:12px}
.btn:disabled{opacity:.55;cursor:not-allowed;transform:none}
.tower{background:var(--nav);border-radius:18px;padding:18px;color:var(--nav-ink);box-shadow:0 22px 60px rgba(11,31,28,.18);position:relative;overflow:hidden}
.tower::after{content:"";position:absolute;inset:-60px -60px auto auto;width:180px;height:180px;border-radius:50%;background:radial-gradient(circle,rgba(45,212,191,.18),transparent 70%);pointer-events:none}
.tower-head{display:flex;justify-content:space-between;align-items:center;padding:2px 4px 12px;font-family:var(--mono);font-size:10px;letter-spacing:.12em;color:var(--nav-muted);text-transform:uppercase}
.layer{display:grid;grid-template-columns:48px minmax(0,1fr) auto;gap:12px;align-items:center;padding:11px 10px;border-radius:10px;border:1px solid transparent;position:relative;z-index:1;transition:.16s}
.layer+.layer{margin-top:4px}
.layer:hover{background:rgba(255,255,255,.055);border-color:rgba(255,255,255,.08)}
.layer-code{font-family:var(--mono);font-size:11px;font-weight:700;letter-spacing:.06em;color:#5eead4;border-left:3px solid #14b8a6;padding-left:8px}
.layer-name{font-size:12.5px;font-weight:650}
.layer-tech{font-size:10.5px;color:var(--nav-muted);margin-top:1px}
.layer-stat{font-family:var(--mono);font-size:10px;color:#b9d7d0;text-align:right;max-width:125px}
.layer-detail{grid-column:2 / -1;font-size:10.5px;color:#7f9a94;line-height:1.45;margin-top:-2px}
.tower-foot{display:flex;justify-content:space-between;gap:10px;padding:12px 4px 0;margin-top:8px;border-top:1px solid rgba(255,255,255,.08);font-family:var(--mono);font-size:9.5px;color:var(--nav-muted)}
.kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px;margin:4px 0 26px}
.kpi{background:var(--surface);border:1px solid var(--line);border-radius:13px;padding:16px 17px;box-shadow:var(--shadow)}
.kpi-label{font-family:var(--mono);font-size:9.5px;letter-spacing:.1em;color:var(--muted);text-transform:uppercase}
.kpi-val{font-size:25px;font-weight:780;letter-spacing:-.03em;margin-top:5px;font-variant-numeric:tabular-nums}
.kpi-sub{font-size:11px;color:var(--muted);margin-top:2px}
.grid-3{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px}
.panel{background:var(--surface);border:1px solid var(--line);border-radius:15px;padding:20px;box-shadow:var(--shadow)}
.panel-head{display:flex;align-items:flex-start;justify-content:space-between;gap:14px;margin-bottom:14px}
.panel-sub{font-size:12px;color:var(--muted);margin-top:3px}
.value-card .vnum{font-family:var(--mono);font-size:11px;color:var(--brand);margin-bottom:10px}
.value-card p{font-size:12.5px;color:var(--muted);line-height:1.65}
.pipeline{display:flex;align-items:center;gap:8px;overflow-x:auto;padding:4px 0 2px}
.pipe-node{flex:1;min-width:112px;border:1px solid var(--line);border-radius:10px;padding:10px 11px;background:var(--surface-2)}
.pipe-node b{display:block;font-size:12px;font-weight:700}
.pipe-node span{display:block;font-family:var(--mono);font-size:9.5px;color:var(--muted);margin-top:2px}
.pipe-arrow{color:var(--line-2);font-family:var(--mono);font-size:13px;flex:none}
.split{display:grid;grid-template-columns:minmax(0,.95fr) minmax(0,1.05fr);gap:18px;align-items:start}
.stack{display:flex;flex-direction:column;gap:16px}
.view-head{margin-bottom:22px}
.view-head .lead{max-width:760px}
.toolbar{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.preset{display:flex;flex-direction:column;align-items:flex-start;gap:2px;border:1px solid var(--line);background:var(--surface);border-radius:10px;padding:8px 11px;text-align:left;transition:.15s;max-width:220px}
.preset:hover{border-color:var(--brand);background:var(--brand-soft)}
.preset.active{border-color:var(--brand);background:var(--brand-soft);box-shadow:inset 0 0 0 1px var(--brand)}
.preset b{font-size:11.5px;font-weight:700}
.preset span{font-family:var(--mono);font-size:9px;color:var(--muted)}
.field-label{font-family:var(--mono);font-size:9.5px;letter-spacing:.1em;color:var(--muted);text-transform:uppercase;margin-bottom:6px;display:block}
select{background:var(--surface);border:1px solid var(--line-2);border-radius:8px;padding:7px 10px;font-size:12px;color:var(--ink)}
textarea.code-editor{width:100%;height:250px;resize:vertical;background:#0b1f1c;color:#d9ece7;border:1px solid #173b35;border-radius:12px;padding:14px 15px;font-family:var(--mono);font-size:12.5px;line-height:1.6;outline:none;tab-size:2}
textarea.code-editor:focus{border-color:#2dd4bf;box-shadow:0 0 0 3px rgba(45,212,191,.12)}
.code-block{background:#0b1f1c;color:#d9ece7;border-radius:11px;padding:13px 14px;font-family:var(--mono);font-size:11.5px;line-height:1.58;overflow:auto;max-height:320px;white-space:pre;border:1px solid #173b35}
.code-block .kw{color:#7dd3fc}
.code-block .str{color:#fcd34d}
.run-row{display:flex;justify-content:space-between;align-items:center;gap:10px;margin-top:12px;flex-wrap:wrap}
.status-pill{display:inline-flex;align-items:center;gap:6px;font-family:var(--mono);font-size:10px;padding:3px 8px;border-radius:999px;border:1px solid var(--line-2);color:var(--muted);background:var(--surface-2);white-space:nowrap}
.status-pill.ok{color:var(--ok);background:var(--ok-soft);border-color:#abefc6}
.status-pill.bad{color:var(--bad);background:var(--bad-soft);border-color:#fecdca}
.status-pill.warn{color:var(--warn);background:var(--warn-soft);border-color:#fedf89}
.meta-line{font-family:var(--mono);font-size:10.5px;color:var(--muted);margin:9px 0 13px;line-height:1.6}
.result-table-wrap{overflow:auto;border:1px solid var(--line);border-radius:10px;max-height:390px}
table{border-collapse:collapse;width:100%;font-size:12px}
th{font-family:var(--mono);font-size:9.5px;letter-spacing:.07em;text-transform:uppercase;color:var(--muted);text-align:left;padding:9px 11px;background:var(--surface-2);border-bottom:1px solid var(--line);position:sticky;top:0;white-space:nowrap}
td{padding:8px 11px;border-bottom:1px solid #edf1ed;vertical-align:top}
tr:last-child td{border-bottom:0}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;font-family:var(--mono);font-size:11.5px}
td.mono{font-family:var(--mono);font-size:11px}
.empty{color:var(--muted);font-size:12px;padding:22px;text-align:center}
.note-list{display:flex;flex-direction:column;gap:6px;margin-top:12px}
.note-item{font-size:11.5px;color:var(--muted);display:flex;gap:7px;align-items:flex-start}
.note-item::before{content:"";width:5px;height:5px;border-radius:50%;background:var(--brand);margin-top:6px;flex:none}
.error-box{background:var(--bad-soft);border:1px solid #fecdca;color:var(--bad);border-radius:10px;padding:11px 13px;font-size:12px;white-space:pre-wrap;word-break:break-word}
.scenario-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:9px}
.scenario{border:1px solid var(--line);background:var(--surface);border-radius:10px;padding:10px 11px;text-align:left;transition:.15s}
.scenario:hover{border-color:var(--brand);background:var(--brand-soft)}
.scenario.active{border-color:var(--brand);background:var(--brand-soft);box-shadow:inset 0 0 0 1px var(--brand)}
.scenario b{display:block;font-size:12px}
.scenario span{display:block;font-size:10.5px;color:var(--muted);margin-top:2px;line-height:1.45}
.verdict{border-radius:13px;padding:17px 18px;border:1px solid var(--line);background:var(--surface-2);display:flex;justify-content:space-between;gap:16px;align-items:center;margin-bottom:14px}
.verdict.ok{background:var(--ok-soft);border-color:#abefc6}
.verdict.bad{background:var(--bad-soft);border-color:#fecdca}
.verdict-title{font-size:20px;font-weight:800;letter-spacing:-.02em}
.verdict-sub{font-size:11.5px;color:var(--muted);margin-top:2px}
.check-detail{font-family:var(--mono);font-size:10.5px;color:var(--muted)}
.cite{display:inline-block;font-family:var(--mono);font-size:9.5px;color:var(--brand-dark);background:var(--brand-soft);border:1px solid #b6e2d9;border-radius:4px;padding:0 4px;margin:0 1px;white-space:nowrap}
.report-text{font-size:14px;line-height:1.9;background:var(--surface-2);border:1px solid var(--line);border-radius:11px;padding:15px 16px}
.stamp{display:inline-flex;align-items:center;gap:6px;font-family:var(--mono);font-size:10px;padding:4px 9px;border-radius:999px;border:1px solid var(--line-2)}
.stamp.ok{color:var(--ok);background:var(--ok-soft);border-color:#abefc6}
.stamp.bad{color:var(--bad);background:var(--bad-soft);border-color:#fecdca}
.workflow-preset{display:flex;justify-content:space-between;align-items:center;gap:14px;border:1px solid var(--line);background:var(--surface);border-radius:11px;padding:11px 13px;text-align:left;width:100%;transition:.15s}
.workflow-preset:hover{border-color:var(--brand);background:var(--brand-soft)}
.workflow-preset.active{border-color:var(--brand);background:var(--brand-soft);box-shadow:inset 0 0 0 1px var(--brand)}
.workflow-preset b{font-size:12.5px}
.workflow-preset span{display:block;font-size:10.5px;color:var(--muted);margin-top:1px}
.workflow-preset .go{font-family:var(--mono);font-size:10px;color:var(--brand);white-space:nowrap}
.chart-bars{display:flex;flex-direction:column;gap:11px;margin-top:6px}
.bar-row{display:grid;grid-template-columns:118px minmax(0,1fr) 78px;gap:11px;align-items:center}
.bar-label{font-size:11.5px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.bar-track{height:22px;border-radius:6px;background:var(--surface-2);border:1px solid var(--line);position:relative;overflow:hidden}
.bar-fill{height:100%;border-radius:5px;background:linear-gradient(90deg,#5eaea2,#0f766e);min-width:3px;transition:width .35s ease}
.bar-row.selected .bar-fill{background:linear-gradient(90deg,#f59e0b,#c2410c)}
.bar-row.selected .bar-label{color:var(--ink);font-weight:700}
.bar-value{font-family:var(--mono);font-size:11px;text-align:right;font-variant-numeric:tabular-nums}
.perf-cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-bottom:16px}
.perf-card{border:1px solid var(--line);border-radius:12px;padding:13px 14px;background:var(--surface-2)}
.perf-card .v{font-size:21px;font-weight:780;letter-spacing:-.03em}
.perf-card .l{font-size:10.5px;color:var(--muted);margin-top:2px}
.evidence-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:13px}
.evidence-card{border:1px solid var(--line);background:var(--surface);border-radius:13px;padding:15px;box-shadow:var(--shadow)}
.evidence-card .top{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px}
.evidence-card .label{font-size:11.5px;font-weight:700;color:var(--muted)}
.evidence-card .value{font-size:18px;font-weight:780;letter-spacing:-.02em}
.evidence-card .detail{font-size:11px;color:var(--muted);line-height:1.55;margin-top:5px}
.evidence-card .source{font-family:var(--mono);font-size:9px;color:#7d8d88;margin-top:10px;word-break:break-all}
.two-col{display:grid;grid-template-columns:1fr 1fr;gap:16px}
.limit-list{list-style:none;display:flex;flex-direction:column;gap:9px}
.limit-list li{font-size:12.5px;color:var(--muted);line-height:1.6;padding-left:16px;position:relative}
.limit-list li::before{content:"";position:absolute;left:0;top:8px;width:6px;height:6px;border:1px solid var(--accent);border-radius:50%}
.footer-note{font-size:11px;color:var(--muted);margin-top:24px;padding-top:15px;border-top:1px solid var(--line)}
.mono{font-family:var(--mono)}
.hidden{display:none!important}
@media (max-width:1100px){
  .app{grid-template-columns:1fr}
  .sidebar{position:static;height:auto;padding:12px 16px;flex-direction:row;align-items:center;gap:14px;overflow-x:auto}
  .brand{padding:0;flex:none}.brand-sub{display:none}
  .nav-label,.sidebar-foot{display:none}
  .nav{flex-direction:row;gap:4px;overflow-x:auto}
  .nav-item{white-space:nowrap;padding:7px 9px}
  .nav-item .num{display:none}
  .topbar{position:static;padding:13px 20px}
  .content{padding:22px 20px 48px}
  .hero,.split,.two-col{grid-template-columns:1fr}
  .kpis,.perf-cards{grid-template-columns:repeat(2,minmax(0,1fr))}
  .grid-3,.evidence-grid{grid-template-columns:1fr 1fr}
}
@media (max-width:680px){
  .kpis,.perf-cards,.grid-3,.evidence-grid,.scenario-grid{grid-template-columns:1fr}
  .bar-row{grid-template-columns:90px minmax(0,1fr) 64px}
  .layer{grid-template-columns:42px minmax(0,1fr)}
  .layer-stat{display:none}
  .layer-detail{grid-column:2}
  .top-chips{display:none}
}
</style>
</head>
<body>
<div class="app">
  <aside class="sidebar">
    <div class="brand">
      <div class="brand-mark">
        <svg viewBox="0 0 24 24" fill="none" stroke="#d9fff8" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7.5 12 4l8 3.5-8 3.5-8-3.5Z"/><path d="m4 12 8 3.5 8-3.5"/><path d="m4 16.5 8 3.5 8-3.5"/></svg>
      </div>
      <div>
        <div class="brand-name">Meta-Lens</div>
        <div class="brand-sub">Warehouse Workbench</div>
      </div>
    </div>
    <div class="nav-label">Workbench</div>
    <nav class="nav" aria-label="主导航">
      <button class="nav-item active" data-view="overview"><span class="num">01</span><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/></svg>总览</button>
      <button class="nav-item" data-view="query"><span class="num">02</span><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="m8 8-4 4 4 4"/><path d="m16 8 4 4-4 4"/><path d="m13 5-2 14"/></svg>语义查询</button>
      <button class="nav-item" data-view="contract"><span class="num">03</span><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 3 4 6v6c0 4.5 3.4 7.7 8 9 4.6-1.3 8-4.5 8-9V6l-8-3Z"/><path d="m9 12 2 2 4-4"/></svg>质量契约</button>
      <button class="nav-item" data-view="reconcile"><span class="num">04</span><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 7h16"/><path d="M7 4 4 7l3 3"/><path d="M20 17H4"/><path d="m17 14 3 3-3 3"/></svg>三路对账</button>
      <button class="nav-item" data-view="performance"><span class="num">05</span><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 20V10"/><path d="M10 20V4"/><path d="M16 20v-7"/><path d="M22 20H2"/></svg>性能实验室</button>
      <button class="nav-item" data-view="workflow"><span class="num">06</span><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 6h16"/><path d="M4 12h10"/><path d="M4 18h7"/><circle cx="18" cy="12" r="2.5"/><circle cx="15" cy="18" r="2.5"/></svg>受控工作流</button>
      <button class="nav-item" data-view="evidence"><span class="num">07</span><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M6 3h9l3 3v15H6z"/><path d="M9 10h6"/><path d="M9 14h6"/><path d="M9 18h4"/></svg>证据与边界</button>
    </nav>
    <div class="sidebar-foot">
      <div class="status-card">
        <div class="status-line"><span class="dot"></span><span id="sideStatusTitle">本地样本库在线</span></div>
        <div class="status-sub" id="sideStatusRows">加载中…</div>
        <div class="status-code" id="sideHash"></div>
      </div>
    </div>
  </aside>

  <main class="main">
    <header class="topbar">
      <div class="crumb"><span>Meta-Lens</span><span>/</span><b id="topTitle">总览</b></div>
      <div class="top-chips">
        <span class="chip good">投数仓开发</span>
        <span class="chip">本地离线 · 无外部依赖</span>
        <span class="chip">DuckDB 真实执行</span>
      </div>
    </header>

    <div class="content">
      <!-- 01 Overview -->
      <section class="view active" id="view-overview">
        <div class="hero">
          <div>
            <div class="eyebrow">Data Warehouse Portfolio · Real Data</div>
            <h1>一条指标，从原始日志到可信答案。</h1>
            <p class="lead">从 OpenDota 与 KuaiRand 原始数据，经 Spark + Iceberg 分层建模、质量契约与三路径对账，进入 MetricQL 语义层。每一个数字都能回到 SQL、查询账本和结果单元格。</p>
            <div class="hero-actions">
              <button class="btn primary" data-jump="query">打开语义查询 →</button>
              <button class="btn" data-jump="contract">运行质量契约</button>
              <button class="btn ghost" data-jump="performance">看性能实验</button>
            </div>
          </div>
          <div class="tower" aria-label="数仓分层">
            <div class="tower-head"><span>Warehouse Layers</span><span>ODS → ADS</span></div>
            <div id="layerStack"></div>
            <div class="tower-foot"><span>Spark 3.5.10 · Iceberg 1.7.1</span><span>DuckDB Serving</span></div>
          </div>
        </div>

        <div class="kpis">
          <div class="kpi"><div class="kpi-label">归档样本 · 曝光明细</div><div class="kpi-val" id="kpiVideoRows">—</div><div class="kpi-sub">固定种子 · 可复现 DuckDB</div></div>
          <div class="kpi"><div class="kpi-label">语义指标 · 双域</div><div class="kpi-val" id="kpiMetrics">—</div><div class="kpi-sub" id="kpiMetricsSub">game / video</div></div>
          <div class="kpi"><div class="kpi-label">MetricFlow 真实差分</div><div class="kpi-val" id="kpiDiff">—</div><div class="kpi-sub">真实 Engine 生成参照 SQL</div></div>
          <div class="kpi"><div class="kpi-label">Spark → Iceberg 冒烟</div><div class="kpi-val" id="kpiIceberg">—</div><div class="kpi-sub">建表 / 追加 / MERGE / 快照</div></div>
        </div>

        <div class="grid-3">
          <div class="panel value-card">
            <div class="vnum">01 / Spark + Iceberg</div>
            <h3>批处理湖仓，不靠单机脚本堆出来</h3>
            <p>ODS → DWD → DWS 显式 schema、去重与 quarantine 隔离；Iceberg 表支持 MERGE、快照与文件重写。当前真实执行引擎为 Spark 3.5.10。</p>
          </div>
          <div class="panel value-card">
            <div class="vnum">02 / Modeling</div>
            <h3>先聚合、再连接，口径写进编译器</h3>
            <p>每个度量先在自己的语义模型内聚合，再按维度连接；比率分子分母分别聚合；过滤与时间不可达时直接拒绝编译，避免静默错数。</p>
          </div>
          <div class="panel value-card">
            <div class="vnum">03 / Quality</div>
            <h3>契约、对账、证据，一条链闭合</h3>
            <p>质量契约可执行并阻断坏数据；三路径对账覆盖明细、宽表与预聚合；每次查询写 query_id 账本，报告数字必须绑定结果单元格。</p>
          </div>
        </div>

        <div class="panel" style="margin-top:16px">
          <div class="panel-head">
            <div><h3>从数据源到可信报告</h3><div class="panel-sub">每个环节都有可重跑的代码与归档证据</div></div>
            <span class="status-pill ok">端到端链路</span>
          </div>
          <div class="pipeline">
            <div class="pipe-node"><b>OpenDota / KuaiRand</b><span>raw + cursor</span></div>
            <span class="pipe-arrow">→</span>
            <div class="pipe-node"><b>ODS → DWD</b><span>clean / quarantine</span></div>
            <span class="pipe-arrow">→</span>
            <div class="pipe-node"><b>DWS 宽表</b><span>grain-specific</span></div>
            <span class="pipe-arrow">→</span>
            <div class="pipe-node"><b>ADS 语义层</b><span>MetricQL → SQL</span></div>
            <span class="pipe-arrow">→</span>
            <div class="pipe-node"><b>报告校验</b><span>query_id citation</span></div>
          </div>
        </div>
      </section>

      <!-- 02 Query -->
      <section class="view" id="view-query">
        <div class="view-head">
          <div class="eyebrow">01 / MetricQL Workbench</div>
          <h2>改查询，立刻看编译与执行。</h2>
          <p class="lead">选择预设或直接编辑 MetricQL。执行走真实编译器与 DuckDB 样本库；切换到 Spark / StarRocks / Trino 时只生成方言 SQL，不假装已在对应引擎执行。</p>
        </div>
        <div class="split">
          <div class="stack">
            <div class="panel">
              <div class="panel-head"><div><h3>查询输入</h3><div class="panel-sub">只接受 MetricQL JSON，不开放任意 SQL</div></div></div>
              <div class="toolbar" id="queryPresets" style="margin-bottom:12px"></div>
              <div style="display:flex;gap:10px;align-items:end;margin-bottom:11px;flex-wrap:wrap">
                <div><label class="field-label" for="queryDomain">Domain</label><select id="queryDomain"></select></div>
                <div><label class="field-label" for="dialectSelect">Target</label><select id="dialectSelect"></select></div>
              </div>
              <textarea class="code-editor" id="queryEditor" spellcheck="false" aria-label="MetricQL JSON"></textarea>
              <div class="run-row">
                <span class="panel-sub">Ctrl / Cmd + Enter 运行</span>
                <button class="btn primary" id="runQueryBtn">运行查询</button>
              </div>
              <div id="queryError" class="error-box hidden" style="margin-top:11px"></div>
            </div>
          </div>
          <div class="stack">
            <div class="panel">
              <div class="panel-head">
                <div><h3>执行结果</h3><div class="panel-sub" id="querySub">等待运行</div></div>
                <span class="status-pill" id="queryStatus">IDLE</span>
              </div>
              <div class="meta-line" id="queryMeta">—</div>
              <div class="result-table-wrap" id="queryTable"><div class="empty">运行查询后在这里查看结果</div></div>
              <div class="note-list" id="queryPlan"></div>
            </div>
            <div class="panel">
              <div class="panel-head"><div><h3>生成 SQL</h3><div class="panel-sub">按所选方言编译；执行结果仅来自 DuckDB</div></div></div>
              <pre class="code-block" id="querySql">—</pre>
            </div>
          </div>
        </div>
      </section>

      <!-- 03 Contract -->
      <section class="view" id="view-contract">
        <div class="view-head">
          <div class="eyebrow">02 / Data Contracts</div>
          <h2>坏数据不是靠人看，是靠契约拦住。</h2>
          <p class="lead">选择一个数据场景，调用真实质量契约引擎。干净数据放行；注入坏数据后必须失败并返回 <span class="mono">BLOCK_DOWNSTREAM</span>。演示使用内存小表，规则逻辑与仓库中的契约实现一致。</p>
        </div>
        <div class="split">
          <div class="stack">
            <div class="panel">
              <div class="panel-head"><div><h3>数据场景</h3><div class="panel-sub">点击任意场景立即运行</div></div></div>
              <div class="scenario-grid" id="contractScenarios"></div>
            </div>
            <div class="panel">
              <div class="panel-head"><div><h3>契约定义</h3><div class="panel-sub">来自 quality/contracts.py 支持的检查类型</div></div></div>
              <div class="note-list">
                <div class="note-item">行数下限：表不能突然变空或骤降</div>
                <div class="note-item">唯一性：主键不能重复</div>
                <div class="note-item">空值率：关键字段空值比例不能越线</div>
                <div class="note-item">值域：数值必须在合法区间</div>
                <div class="note-item">均值漂移：分布偏移超过阈值即失败</div>
              </div>
            </div>
          </div>
          <div class="panel">
            <div class="panel-head"><div><h3>契约执行结果</h3><div class="panel-sub" id="contractSub">等待运行</div></div><span class="status-pill" id="contractStatus">IDLE</span></div>
            <div class="verdict" id="contractVerdict">
              <div><div class="verdict-title" id="contractVerdictTitle">—</div><div class="verdict-sub" id="contractVerdictSub">选择左侧场景</div></div>
            </div>
            <div class="result-table-wrap" id="contractChecks"><div class="empty">运行后查看逐项检查</div></div>
          </div>
        </div>
      </section>

      <!-- 04 Reconcile -->
      <section class="view" id="view-reconcile">
        <div class="view-head">
          <div class="eyebrow">03 / Reconciliation</div>
          <h2>同一口径，换一条计算路径也要对得上。</h2>
          <p class="lead">实时对账在归档样本库上比较视频曝光明细与 <span class="mono">video_daily</span> 预聚合；历史快照来自服务器全量数据的三路径对账。它们验证的是同一服务层快照内的计数一致性，不是跨引擎对账。</p>
        </div>
        <div class="split">
          <div class="panel">
            <div class="panel-head"><div><h3>样本库实时对账</h3><div class="panel-sub" id="reconcileLiveSub">DWD 明细 vs DWS video_daily</div></div><button class="btn small" id="rerunReconcile">重新对账</button></div>
            <div class="result-table-wrap" id="reconcileLive"><div class="empty">加载中…</div></div>
            <div class="note-list"><div class="note-item">两条路径都直接查询同一归档 DuckDB，差值为 0 才算通过。</div></div>
          </div>
          <div class="panel">
            <div class="panel-head"><div><h3>全量三路径历史快照</h3><div class="panel-sub" id="reconcileHistSub">DWD 明细 / DWS 宽表 / 服务层预聚合</div></div><span class="status-pill" id="reconcileStatus">LOADING</span></div>
            <div class="result-table-wrap" id="reconcileHist"><div class="empty">加载中…</div></div>
            <div class="note-list"><div class="note-item">历史全量数字来自服务器归档报告，不代表当前本地样本规模。</div></div>
          </div>
        </div>
      </section>

      <!-- 05 Performance -->
      <section class="view" id="view-performance">
        <div class="view-head">
          <div class="eyebrow">04 / Performance Lab</div>
          <h2>真实热点 key 下，Join 策略不是越多越好。</h2>
          <p class="lead">在服务器真实 Dota 2 玩家对局明细上比较五种 Join 策略：默认、AQE、加盐、广播、热点拆分。所有策略必须输出相同行数与校验和，再比较耗时与任务倾斜。</p>
        </div>
        <div id="perfRoot">
          <div class="panel"><div class="empty">性能实验数据未归档。运行 Spark 实验后写入 runs/skew_experiment/latest.json。</div></div>
        </div>
        <div class="panel" id="lakehouseRoot" style="margin-top:18px">
          <div class="empty">流式湖仓生态数据未归档。在服务器运行 Kafka → Flink → Paimon 后写入 runs/lakehouse_ecosystem.json。</div>
        </div>
      </section>

      <!-- 06 Workflow -->
      <section class="view" id="view-workflow">
        <div class="view-head">
          <div class="eyebrow">05 / Governed Workflow</div>
          <h2>先保证每个数字有出处，再谈自主规划。</h2>
          <p class="lead">这是确定性受控分析工作流：白名单工具只允许 MetricQL 取数，报告生成后由校验器逐项核对数字与查询单元格。它不调用 LLM；项目另提供真实 LLM 工具调用 Agent（agent/llm_agent.py），在 BFCL v4 200 题上通过 170 题（85.0%）。</p>
        </div>
        <div class="split">
          <div class="stack">
            <div class="panel">
              <div class="panel-head"><div><h3>受控问题</h3><div class="panel-sub">从固定问题选择，确定性执行</div></div><span class="status-pill warn">确定性工作流（非 LLM）</span></div>
              <div class="stack" id="workflowPresets" style="gap:8px"></div>
            </div>
            <div class="panel">
              <div class="panel-head"><div><h3>能力边界</h3><div class="panel-sub">区分确定性工作流与真实 LLM Agent</div></div></div>
              <ul class="limit-list">
                <li>本页工作流不调用 LLM；真实 LLM Agent 见 agent/llm_agent.py，BFCL v4 200 题工具调用 170/200（85.0%）。</li>
                <li>未跑 DABstep / Spider 2.0 / BIRD 数据 Agent 榜单；BFCL 衡量函数调用，不等同于端到端数据分析能力。</li>
                <li>校验器检查数值证据，不理解完整自然语言语义。</li>
                <li>RCA 分解是观察性归因，不是因果结论。</li>
              </ul>
            </div>
          </div>
          <div class="panel">
            <div class="panel-head"><div><h3>工作流输出</h3><div class="panel-sub" id="workflowSub">选择左侧问题</div></div><span class="stamp" id="workflowStamp">IDLE</span></div>
            <div class="report-text" id="workflowReport">运行后在这里查看带引用的回答。</div>
            <div id="workflowIssues" class="note-list"></div>
            <div class="meta-line" id="workflowMeta" style="margin-top:12px">—</div>
            <pre class="code-block" id="workflowSql" style="max-height:220px">—</pre>
            <div class="result-table-wrap" id="workflowTable" style="margin-top:12px"><div class="empty">查询结果会显示在这里</div></div>
          </div>
        </div>
      </section>

      <!-- 07 Evidence -->
      <section class="view" id="view-evidence">
        <div class="view-head">
          <div class="eyebrow">06 / Evidence & Boundaries</div>
          <h2>能拿出手的，是已经跑过的证据。</h2>
          <p class="lead">每个数字都绑定归档文件；未运行的实验明确标注边界，不用适配器存在冒充结果。</p>
        </div>
        <div class="evidence-grid" id="evidenceGrid"></div>
        <div class="two-col" style="margin-top:18px">
          <div class="panel">
            <div class="panel-head"><div><h3>核心工程能力与证据</h3><div class="panel-sub">已实测能力</div></div></div>
            <ul class="limit-list">
              <li><b>Spark / Iceberg：</b>批处理 ODS→DWD→DWS、Iceberg MERGE/快照/文件重写冒烟，以及真实 Join 倾斜实验。</li>
              <li><b>数据建模：</b>双业务域分层模型、明确粒度、先聚合后连接、去重与比率保护。</li>
              <li><b>质量与对账：</b>可执行数据契约、坏数据阻断、三路径计数一致性。</li>
              <li><b>性能优化：</b>热点 key 分布、五策略 Join 对比、输出行数与校验和一致性约束。</li>
            </ul>
          </div>
          <div class="panel">
            <div class="panel-head"><div><h3>当前边界与未完成项</h3><div class="panel-sub">不夸大、不省略</div></div></div>
            <ul class="limit-list" id="evidenceLimits"></ul>
          </div>
        </div>
        <div class="footer-note">Meta-Lens interactive platform · 数据来自归档样本与已落盘 run card · 页面不加载任何外部脚本、字体或图片。</div>
      </section>
    </div>
  </main>
</div>

<script>
const S = {meta:null, view:'overview', queryPreset:null, contractScenario:'clean', perfMode:null, workflowPreset:null, reconcileLoaded:false};
const VIEW_TITLES = {overview:'总览', query:'语义查询', contract:'质量契约', reconcile:'三路对账', performance:'性能实验室', workflow:'受控工作流', evidence:'证据与边界'};
const DIALECT_LABEL = {duckdb:'DuckDB · 执行', spark:'Spark SQL · 仅编译', starrocks:'StarRocks SQL · 仅编译', trino:'Trino SQL · 仅编译'};

function $(id){return document.getElementById(id)}
function esc(v){return String(v==null?'':v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function fmtInt(n){return Number(n||0).toLocaleString('en-US')}
function fmtNum(n,d){const x=Number(n); return Number.isFinite(x)?x.toFixed(d==null?2:d):'—'}
function fmtCell(v){
  if(v==null) return '—';
  if(typeof v==='number'){
    if(Number.isInteger(v)) return fmtInt(v);
    return Math.abs(v)<1 && v!==0 ? fmtNum(v,4) : fmtNum(v,2);
  }
  return esc(v);
}
function sqlHtml(sql){
  return esc(sql).replace(/\b(SELECT|FROM|WHERE|GROUP BY|ORDER BY|LIMIT|JOIN|LEFT|FULL OUTER|INNER|ON|AS|AND|OR|CASE|WHEN|THEN|ELSE|END|SUM|COUNT|AVG|CAST|DOUBLE|NULLIF|BETWEEN|DISTINCT|COALESCE)\b/g,'<span class="kw">$1</span>');
}
async function api(path, options){
  const res = await fetch(path, options);
  let data = null;
  try{data = await res.json()}catch(e){data = {ok:false,error:'响应不是合法 JSON'}}
  if(!res.ok || data.ok === false){throw new Error(data.error || ('HTTP '+res.status))}
  return data;
}
function tableHtml(columns, rows, opts){
  if(!rows || !rows.length) return '<div class="empty">'+(opts&&opts.empty?opts.empty:'没有返回行')+'</div>';
  const cols = columns && columns.length ? columns : Object.keys(rows[0]);
  const numCols = new Set();
  cols.forEach(c=>{if(rows.some(r=>typeof r[c]==='number')) numCols.add(c)});
  const head = cols.map(c=>'<th class="'+(numCols.has(c)?'num':'')+'">'+esc(c)+'</th>').join('');
  const body = rows.map(r=>'<tr>'+cols.map(c=>'<td class="'+(numCols.has(c)?'num':'')+'">'+fmtCell(r[c])+'</td>').join('')+'</tr>').join('');
  return '<table><thead><tr>'+head+'</tr></thead><tbody>'+body+'</tbody></table>';
}
function status(el, text, cls){el.textContent=text; el.className='status-pill'+(cls?' '+cls:'')}

function switchView(view){
  if(!VIEW_TITLES[view]) return;
  S.view = view;
  document.querySelectorAll('.view').forEach(v=>v.classList.toggle('active', v.id==='view-'+view));
  document.querySelectorAll('.nav-item').forEach(b=>b.classList.toggle('active', b.dataset.view===view));
  $('topTitle').textContent = VIEW_TITLES[view];
  if(history.replaceState) history.replaceState(null,'','#'+view);
  window.scrollTo({top:0,behavior:'smooth'});
  if(view==='reconcile' && !S.reconcileLoaded) loadReconcile();
}

function renderOverview(meta){
  const s = meta.sample;
  $('sideStatusRows').textContent = fmtInt(s.rows.video_impression)+' 曝光 · '+fmtInt(s.rows.dota_player_match)+' 玩家行';
  $('sideHash').textContent = 'sha256 '+(s.sha256||'').slice(0,16)+'…';
  $('kpiVideoRows').textContent = fmtInt(s.rows.video_impression);
  $('kpiMetrics').textContent = fmtInt(meta.metrics_total);
  $('kpiMetricsSub').textContent = Object.keys(meta.metrics_by_domain).map(d=>d+' '+meta.metrics_by_domain[d]).join(' / ');
  const mf = meta.evidence.find(e=>e.id==='metricflow');
  $('kpiDiff').textContent = mf ? mf.value : '—';
  const ice = meta.evidence.find(e=>e.id==='spark_iceberg');
  $('kpiIceberg').textContent = ice ? ice.value : '—';
  $('layerStack').innerHTML = meta.layers.map(l=>'<div class="layer"><div class="layer-code">'+esc(l.code)+'</div><div><div class="layer-name">'+esc(l.name)+'</div><div class="layer-tech">'+esc(l.tech)+'</div></div><div class="layer-stat">'+esc(l.stats)+'</div><div class="layer-detail">'+esc(l.detail)+'</div></div>').join('');
}

function renderQueryPresets(meta){
  $('queryPresets').innerHTML = meta.query_presets.map(p=>'<button class="preset" data-preset="'+p.id+'"><b>'+esc(p.name)+'</b><span>'+esc(p.domain)+' · '+esc(p.description)+'</span></button>').join('');
  document.querySelectorAll('#queryPresets .preset').forEach(b=>b.addEventListener('click',()=>selectQueryPreset(b.dataset.preset)));
  const domainSel = $('queryDomain');
  domainSel.innerHTML = Object.keys(meta.metrics_by_domain).map(d=>'<option value="'+d+'">'+d+'</option>').join('');
  $('dialectSelect').innerHTML = meta.dialects.map(d=>'<option value="'+d+'">'+(DIALECT_LABEL[d]||d)+'</option>').join('');
  selectQueryPreset(meta.query_presets[0].id);
}
function selectQueryPreset(id){
  const p = S.meta.query_presets.find(x=>x.id===id);
  if(!p) return;
  S.queryPreset = id;
  document.querySelectorAll('#queryPresets .preset').forEach(b=>b.classList.toggle('active', b.dataset.preset===id));
  $('queryDomain').value = p.domain;
  $('queryEditor').value = JSON.stringify(p.query,null,2);
  $('queryError').classList.add('hidden');
}
async function runQuery(){
  const btn = $('runQueryBtn');
  let payload;
  try{payload = JSON.parse($('queryEditor').value)}catch(e){showQueryError('JSON 解析失败：'+e.message); return}
  const body = {domain:$('queryDomain').value, dialect:$('dialectSelect').value, query:payload};
  btn.disabled = true; btn.textContent = '编译中…';
  $('queryError').classList.add('hidden');
  status($('queryStatus'),'RUNNING','warn');
  try{
    const r = await api('/api/query',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    status($('queryStatus'), r.executed ? 'EXECUTED' : 'COMPILED', r.executed ? 'ok' : 'warn');
    $('querySub').textContent = r.executed ? (r.domain+' · '+r.dialect+' · 真实执行') : (r.domain+' · '+r.dialect+' · 仅编译，未执行');
    $('queryMeta').textContent = r.executed
      ? ('query_id='+r.query_id+' · 返回 '+r.returned_rows+' 行'+(r.truncated?'（已截断）':'')+' · 执行 '+fmtNum(r.elapsed_ms,2)+' ms · '+r.subquery_count+' 个聚合子查询')
      : ('仅生成 '+r.dialect+' 方言 SQL，未在对应引擎执行 · '+r.subquery_count+' 个聚合子查询');
    $('querySql').innerHTML = sqlHtml(r.sql || '');
    $('queryTable').innerHTML = r.executed ? tableHtml(r.columns, r.rows) : '<div class="empty">当前只编译 SQL，不执行。切回 DuckDB 可查看真实结果。</div>';
    $('queryPlan').innerHTML = (r.plan_notes||[]).map(n=>'<div class="note-item">'+esc(n)+'</div>').join('');
  }catch(e){
    showQueryError(e.message);
    status($('queryStatus'),'ERROR','bad');
    $('querySub').textContent = '查询失败';
  }finally{btn.disabled=false; btn.textContent='运行查询'}
}
function showQueryError(msg){
  const box = $('queryError'); box.textContent = msg; box.classList.remove('hidden');
  $('querySql').textContent = '—';
  $('queryTable').innerHTML = '<div class="empty">没有可展示的结果</div>';
}

function renderContractScenarios(meta){
  $('contractScenarios').innerHTML = meta.contract_scenarios.map(s=>'<button class="scenario" data-scenario="'+s.id+'"><b>'+esc(s.label)+'</b><span>'+esc(s.desc)+'</span></button>').join('');
  document.querySelectorAll('#contractScenarios .scenario').forEach(b=>b.addEventListener('click',()=>runContract(b.dataset.scenario)));
}
function checkDetail(c){
  if(c.type==='row_count_min') return c.actual+' 行 / 下限 '+c.min;
  if(c.type==='unique') return '重复 '+c.duplicates+' 行';
  if(c.type==='null_rate_max') return '空值率 '+(c.actual*100).toFixed(1)+'% / 上限 '+(c.max*100).toFixed(1)+'%';
  if(c.type==='range') return '越界 '+c.violations+' 行 / 区间 ['+c.min+','+c.max+']';
  if(c.type==='mean_shift_max') return '均值 '+fmtNum(c.actual_mean,2)+' / 偏移 '+fmtNum(c.shift,2)+' / 上限 '+c.max_shift;
  return '—';
}
async function runContract(scenario){
  S.contractScenario = scenario;
  document.querySelectorAll('#contractScenarios .scenario').forEach(b=>b.classList.toggle('active', b.dataset.scenario===scenario));
  status($('contractStatus'),'RUNNING','warn');
  try{
    const r = await api('/api/contract',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({scenario})});
    const v = $('contractVerdict');
    v.className = 'verdict '+(r.blocked?'bad':'ok');
    $('contractVerdictTitle').textContent = r.blocked ? 'BLOCKED · 阻断下游' : 'PASS · 放行下游';
    $('contractVerdictSub').textContent = r.label+'：'+r.description+' · 动作 '+r.action;
    $('contractSub').textContent = r.label+' · '+r.checks.length+' 项检查';
    status($('contractStatus'), r.blocked ? 'BLOCKED' : 'PASS', r.blocked ? 'bad' : 'ok');
    $('contractChecks').innerHTML = tableHtml(['check','type','detail','status'], r.checks.map(c=>({
      check:c.name, type:c.type, detail:checkDetail(c), status:c.ok?'PASS':'FAIL'
    })));
  }catch(e){
    status($('contractStatus'),'ERROR','bad');
    $('contractChecks').innerHTML = '<div class="empty">'+esc(e.message)+'</div>';
  }
}

async function loadReconcile(){
  S.reconcileLoaded = true;
  status($('reconcileStatus'),'RUNNING','warn');
  try{
    const r = await api('/api/reconcile');
    $('reconcileLiveSub').textContent = r.live_ok ? '样本实时对账 · 全部一致' : '样本实时对账 · 存在差异';
    $('reconcileLive').innerHTML = tableHtml(['metric','detail','dws','delta','status'], r.live.map(x=>({
      metric:x.metric, detail:fmtInt(x.detail), dws:fmtInt(x.dws), delta:fmtInt(x.delta), status:x.ok?'PASS':'FAIL'
    })));
    $('reconcileStatus').textContent = r.historical_ok ? 'ALL MATCH' : 'MISMATCH';
    $('reconcileStatus').className = 'status-pill '+(r.historical_ok?'ok':'bad');
    $('reconcileHistSub').textContent = '全量历史快照 · '+r.historical.length+' 项指标 · '+r.scope;
    $('reconcileHist').innerHTML = tableHtml(['domain','metric','detail','wide_table','materialized','status'], r.historical.map(x=>({
      domain:x.domain, metric:x.metric, detail:fmtInt(x.detail), wide_table:fmtInt(x.wide_table), materialized:fmtInt(x.materialized), status:x.ok?'PASS':'FAIL'
    })));
  }catch(e){
    status($('reconcileStatus'),'ERROR','bad');
    $('reconcileHist').innerHTML = '<div class="empty">'+esc(e.message)+'</div>';
  }
}

function renderPerformance(perf){
  if(!perf || !perf.modes || !perf.modes.length){
    $('perfRoot').innerHTML = '<div class="panel"><div class="empty">性能实验数据未归档。</div></div>';
    return;
  }
  const ds = perf.dataset || {};
  const modes = perf.modes;
  if(!S.perfMode || !modes.some(m=>m.mode===S.perfMode)) S.perfMode = perf.best_mode || modes[0].mode;
  const best = modes.find(m=>m.mode===perf.best_mode) || modes[0];
  const def = modes.find(m=>m.mode==='default') || modes[0];
  const aqe = modes.find(m=>m.mode==='aqe');
  const reduction = aqe && def ? ((def.median_elapsed_s - aqe.median_elapsed_s) / def.median_elapsed_s * 100) : 0;
  $('perfRoot').innerHTML =
    '<div class="perf-cards">'+
      '<div class="perf-card"><div class="v">'+fmtInt(ds.rows)+'</div><div class="l">真实玩家对局明细行数</div></div>'+
      '<div class="perf-card"><div class="v">'+fmtNum(ds.key_skew_ratio,1)+'×</div><div class="l">热点 key 行数 / 中位账号行数（'+fmtInt(ds.max_key_rows)+' vs '+fmtInt(ds.median_key_rows)+'）</div></div>'+
      '<div class="perf-card"><div class="v">'+esc(best.label)+'</div><div class="l">最快策略 · 中位 '+fmtNum(best.median_elapsed_s,2)+' s</div></div>'+
      '<div class="perf-card"><div class="v">'+(reduction>=0?'-':'+')+fmtNum(Math.abs(reduction),1)+'%</div><div class="l">AQE 中位耗时相对默认变化</div></div>'+
    '</div>'+
    '<div class="split">'+
      '<div class="panel">'+
        '<div class="panel-head"><div><h3>中位耗时对比</h3><div class="panel-sub">'+perf.trials+' 轮实验 · 同一数据与输出校验 · 点击柱子切换详情</div></div><span class="status-pill ok">'+modes.length+' 策略</span></div>'+
        '<div class="chart-bars" id="perfBars"></div>'+
        '<div class="note-list"><div class="note-item">'+esc(perf.headline||'')+'</div><div class="note-item">'+esc(perf.note||'')+'</div></div>'+
      '</div>'+
      '<div class="panel">'+
        '<div class="panel-head"><div><h3>输出一致性</h3><div class="panel-sub">先校验结果，再比较性能</div></div></div>'+
        '<div class="result-table-wrap" id="perfTable"></div>'+
      '</div>'+
    '</div>'+
    '<div class="panel" style="margin-top:16px">'+
      '<div class="panel-head"><div><h3 id="perfStageTitle">Stage 任务分布</h3><div class="panel-sub">所有含 shuffle 的 stage；Spark 以 collect action 命名 stage，不能仅凭名称识别 Join</div></div><span class="status-pill" id="perfModePill"></span></div>'+
      '<div class="result-table-wrap" id="perfStages"></div>'+
    '</div>';
  document.querySelectorAll('.bar-row').forEach(row=>row.addEventListener('click',()=>{S.perfMode=row.dataset.mode; renderPerformance(perf)}));
  const maxT = Math.max.apply(null, modes.map(m=>m.median_elapsed_s));
  $('perfBars').innerHTML = modes.map(m=>'<div class="bar-row'+(m.mode===S.perfMode?' selected':'')+'" data-mode="'+m.mode+'" role="button" tabindex="0"><div class="bar-label">'+esc(m.label)+'</div><div class="bar-track"><div class="bar-fill" style="width:'+Math.max(3,(m.median_elapsed_s/maxT*100)).toFixed(1)+'%"></div></div><div class="bar-value">'+fmtNum(m.median_elapsed_s,2)+' s</div></div>').join('');
  $('perfTable').innerHTML = tableHtml(['mode','median_s','range_s','speedup','rows','checksum_ok'], modes.map(m=>({
    mode:m.label, median_s:fmtNum(m.median_elapsed_s,2), range_s:fmtNum(m.min_elapsed_s,2)+'–'+fmtNum(m.max_elapsed_s,2),
    speedup:(m.speedup_vs_default==null?'—':fmtNum(m.speedup_vs_default,2)+'×'), rows:fmtInt(m.output_rows), checksum_ok:m.all_rows_match?'PASS':'FAIL'
  })));
  const cur = modes.find(m=>m.mode===S.perfMode) || modes[0];
  $('perfStageTitle').textContent = cur.label+' · Stage 任务分布';
  $('perfModePill').textContent = cur.mode;
  const stages = (cur.sample_stages||[]).slice().sort((a,b)=>b.max_task_ms-a.max_task_ms).slice(0,8);
  $('perfStages').innerHTML = stages.length ? tableHtml(['stage','tasks','max_task_ms','median_task_ms','skew_ratio','shuffle_read_mb','shuffle_write_mb'], stages.map(s=>({
    stage:s.stage_id, tasks:s.tasks, max_task_ms:fmtNum(s.max_task_ms,0), median_task_ms:fmtNum(s.median_task_ms,0),
    skew_ratio:fmtNum(s.skew_ratio,2), shuffle_read_mb:fmtNum((s.shuffle_read_bytes||0)/1048576,1), shuffle_write_mb:fmtNum((s.shuffle_write_bytes||0)/1048576,1)
  }))) : '<div class="empty">该策略未采集到 stage 指标</div>';
}

function renderWorkflowPresets(meta){
  $('workflowPresets').innerHTML = meta.workflow_presets.map(p=>'<button class="workflow-preset" data-wf="'+p.id+'"><div><b>'+esc(p.name)+'</b><span>'+esc(p.description)+'</span></div><span class="go">运行 →</span></button>').join('');
  document.querySelectorAll('.workflow-preset').forEach(b=>b.addEventListener('click',()=>runWorkflow(b.dataset.wf)));
  runWorkflow(meta.workflow_presets[0].id);
}
function citeHtml(text){
  return esc(text).replace(/\[q:([A-Za-z0-9_\-]+):(\d+):([A-Za-z0-9_]+)\]/g,'<span class="cite">[q:$1:$2:$3]</span>');
}
async function runWorkflow(preset){
  S.workflowPreset = preset;
  document.querySelectorAll('.workflow-preset').forEach(b=>b.classList.toggle('active', b.dataset.wf===preset));
  const stamp = $('workflowStamp'); stamp.textContent='RUNNING'; stamp.className='stamp';
  try{
    const r = await api('/api/workflow',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({preset})});
    $('workflowSub').textContent = r.name+' · '+r.domain+' · '+(r.uses_llm?'LLM':'确定性白名单');
    stamp.textContent = r.verified ? 'VERIFIED · 引用校验通过' : 'FAILED · 校验未通过';
    stamp.className = 'stamp '+(r.verified?'ok':'bad');
    $('workflowReport').innerHTML = citeHtml(r.answer);
    $('workflowIssues').innerHTML = (r.issues||[]).length ? '<div class="error-box">'+esc(JSON.stringify(r.issues))+'</div>' : '<div class="note-item">每个数字都匹配查询结果单元格。</div>';
    $('workflowMeta').textContent = 'query_id='+r.evidence.query_id+' · '+r.evidence.row_count+' 行 · '+fmtNum(r.evidence.elapsed_ms,2)+' ms · 模式 '+r.mode;
    $('workflowSql').innerHTML = sqlHtml(r.evidence.sql || '');
    const cols = r.evidence.rows.length ? Object.keys(r.evidence.rows[0]) : [];
    $('workflowTable').innerHTML = tableHtml(cols, r.evidence.rows);
  }catch(e){
    stamp.textContent='ERROR'; stamp.className='stamp bad';
    $('workflowReport').textContent = '运行失败：'+e.message;
  }
}

function renderEvidence(meta){
  const toneClass = t => t==='ok' ? 'ok' : 'warn';
  $('evidenceGrid').innerHTML = meta.evidence.map(e=>'<div class="evidence-card"><div class="top"><span class="label">'+esc(e.label)+'</span><span class="status-pill '+toneClass(e.tone)+'">'+(e.tone==='ok'?'VERIFIED':'CHECK')+'</span></div><div class="value">'+esc(e.value)+'</div><div class="detail">'+esc(e.detail)+'</div><div class="source">'+esc(e.source)+'</div></div>').join('');
  $('evidenceLimits').innerHTML = meta.limitations.map(x=>'<li>'+esc(x)+'</li>').join('');
}

function renderLakehouse(lake, fault){
  const root = $('lakehouseRoot');
  if(!root) return;
  if(!lake || !lake.components){
    root.innerHTML = '<div class="empty">流式湖仓生态数据未归档。在服务器运行 Kafka → Flink → Paimon 后写入 runs/lakehouse_ecosystem.json。</div>';
    return;
  }
  const kafka = lake.components.kafka || {};
  const flink = lake.components.flink || {};
  const job = (lake.pipeline && lake.pipeline.flink_job) || {};
  const res = lake.result || {};
  const cons = lake.consistency || {};
  const byVideo = res.by_video || {};
  const vids = Object.keys(byVideo);
  const ok = job.state === 'RUNNING' && cons.ok;
  const mismatchCount = cons.mismatch_count != null ? cons.mismatch_count : (cons.mismatches||[]).length;
  const totals = cons.paimon_totals || res.totals || {};
  const faultRec = (fault && fault.recovery) || {};
  const faultAfter = (fault && fault.after) || {};
  const lateLine = cons.late_expected != null ? '<li>迟到侧输出：'+fmtInt(cons.late_side_output)+' / '+fmtInt(cons.late_expected)+' 条一致（Flink sideOutputLateData）</li>' : '';
  const faultCount = fault && fault.fault_count ? fault.fault_count : 1;
  const faultRecovered = fault && fault.faults_recovered != null ? fault.faults_recovered : (faultRec && faultRec.restored_from_checkpoint ? faultCount : 0);
  const faultLine = fault ? '<li>故障恢复：TaskManager 强杀 '+fmtInt(faultRecovered)+'/'+fmtInt(faultCount)+' 次恢复，restored checkpoint '+fmtInt(faultRec.checkpoints_after?faultRec.checkpoints_after.restored:0)+' 次，恢复后不一致 '+fmtInt(faultAfter.mismatch_count)+'</li>' : '';
  root.innerHTML =
    '<div class="panel-head"><div><h3>流式湖仓生态</h3><div class="panel-sub">Kafka（KRaft）→ Flink SQL 1 分钟滚动窗口 → Paimon 主键表 · 批流对账 '+fmtInt(cons.closed_windows)+' 窗口</div></div><span class="status-pill '+(ok?'ok':'warn')+'">'+(ok?'RUNNING · 一致':'待核')+'</span></div>'+
    '<div class="perf-cards">'+
      '<div class="perf-card"><div class="v">'+esc(kafka.mode||'KRaft')+'</div><div class="l">Kafka 模式 · 主题 '+(kafka.topic_present?'在线':'缺失')+'</div></div>'+
      '<div class="perf-card"><div class="v">'+esc(job.state||'—')+'</div><div class="l">Flink 流式作业状态</div></div>'+
      '<div class="perf-card"><div class="v">'+fmtInt(job.checkpoints_completed)+'</div><div class="l">已完成 checkpoint 次数</div></div>'+
      '<div class="perf-card"><div class="v">'+fmtInt(res.rows)+'</div><div class="l">Paimon 聚合结果行数</div></div>'+
    '</div>'+
    '<div class="two-col" style="margin-top:14px">'+
      '<div class="panel"><div class="panel-head"><div><h3>Paimon 聚合结果</h3><div class="panel-sub">'+esc(res.table||'')+' · 按视频汇总（'+fmtInt(res.window_count)+' 个 1 分钟窗口）</div></div></div>'+
        '<div class="result-table-wrap">'+(vids.length?tableHtml(['video_id','impressions','clicks','long_views'], vids.map(v=>({video_id:v, impressions:byVideo[v].impressions, clicks:byVideo[v].clicks, long_views:byVideo[v].long_views}))):'<div class="empty">暂无聚合结果</div>')+'</div>'+
      '</div>'+
      '<div class="panel"><div class="panel-head"><div><h3>流批对账</h3><div class="panel-sub">Kafka 原始事件按 UTC 1 分钟窗口重算 vs Paimon 聚合</div></div><span class="status-pill '+(cons.ok?'ok':'warn')+'">'+(cons.ok?'PASS':'CHECK')+'</span></div>'+
        '<ul class="limit-list">'+
          '<li>Kafka 事件数：'+fmtInt(cons.kafka_events)+'</li>'+
          '<li>已关闭窗口数：'+fmtInt(cons.closed_windows)+'</li>'+
          '<li>Paimon 聚合行数：'+fmtInt(cons.paimon_rows)+'</li>'+
          '<li>不一致项：'+fmtInt(mismatchCount)+'</li>'+
          '<li>待关闭窗口：'+esc((cons.pending_windows||[]).join('、')||'无')+'</li>'+
          '<li>批流总量：曝光 '+fmtInt(totals.impressions)+' · 点击 '+fmtInt(totals.clicks)+' · 长播 '+fmtInt(totals.long_views)+'</li>'+
          lateLine+
          faultLine+
        '</ul>'+
      '</div>'+
    '</div>';
}

async function boot(){
  try{
    const meta = await api('/api/meta');
    S.meta = meta;
    renderOverview(meta);
    renderQueryPresets(meta);
    runQuery();
    renderContractScenarios(meta);
    renderPerformance(meta.performance);
    renderLakehouse(meta.lakehouse, meta.fault_recovery);
    renderWorkflowPresets(meta);
    renderEvidence(meta);
    runContract('clean');
    const hash = (location.hash||'').replace('#','');
    if(VIEW_TITLES[hash]) switchView(hash);
    document.querySelectorAll('.nav-item').forEach(b=>b.addEventListener('click',()=>switchView(b.dataset.view)));
    document.querySelectorAll('[data-jump]').forEach(b=>b.addEventListener('click',()=>switchView(b.dataset.jump)));
    $('runQueryBtn').addEventListener('click',runQuery);
    $('queryEditor').addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&e.key==='Enter'){e.preventDefault(); runQuery()}});
    $('rerunReconcile').addEventListener('click',loadReconcile);
  }catch(e){
    document.body.insertAdjacentHTML('afterbegin','<div class="error-box" style="margin:20px">平台初始化失败：'+esc(e.message)+'</div>');
  }
}
boot();
</script>
</body>
</html>
"""
