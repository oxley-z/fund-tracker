#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中/美/日长期房价超级 K 线面板生成器。

读取 data/housing_indices.json，生成单文件交互式页面 web/housing_dashboard.html，
供主看板 index.html 第六页「其他 → 房价」通过 iframe 懒加载嵌入，也可直接双击打开。

用法:
    python housing_dashboard.py
"""

from __future__ import annotations

import json
import os
import sys

DATA_FILE = os.path.join("data", "housing_indices.json")
OUTPUT_HTML = os.path.join("web", "housing_dashboard.html")

HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<title>中/美/日长期房价超级 K 线面板</title>
<script>
(function () {
  var t = 'light';
  try {
    var qs = new URLSearchParams(window.location.search);
    if (qs.get('theme') === 'dark') t = 'dark';
    else if (qs.get('theme') === 'light') t = 'light';
    else if (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) t = 'dark';
  } catch (e) {}
  document.documentElement.setAttribute('data-theme', t);
})();
</script>
<script src="https://cdn.jsdelivr.net/npm/echarts@5.5.0/dist/echarts.min.js"></script>
<style>
:root {
  /* 与 ETF 份额 / CFTC 看板同一套设计变量 */
  --bg: #eef1f5;
  --card: #ffffff;
  --card-soft: #f7f9fb;
  --chip: #f2f5f9;
  --chip-on: #e7eefb;
  --border: #e2e7ee;
  --text: #141b24;
  --sub: #5c6775;
  --muted: #65707e;
  --accent: #1a6dd4;
  --up: #d93a2b;
  --up-bg: rgba(217, 58, 43, 0.10);
  --down: #0f8a5f;
  --down-bg: rgba(15, 138, 95, 0.10);
  --warm: #b45309;
  --warm-bg: rgba(180, 83, 9, 0.10);
  --shadow: 0 1px 2px rgba(16, 24, 40, 0.05);
  --radius: 10px;
  --grid: #eef2f7;
}
[data-theme="dark"] {
  color-scheme: dark;
  --bg: #14161a;
  --card: #1b1e24;
  --card-soft: #20242c;
  --chip: #1e242c;
  --chip-on: #22303f;
  --border: #2c313a;
  --text: #d7dae0;
  --sub: #9aa3b2;
  --muted: #8b93a1;
  --accent: #69a8ff;
  --up: #ff6f5f;
  --up-bg: rgba(255, 111, 95, 0.14);
  --down: #3ecf8e;
  --down-bg: rgba(62, 207, 142, 0.14);
  --warm: #f5a524;
  --warm-bg: rgba(245, 165, 36, 0.14);
  --shadow: 0 1px 2px rgba(0, 0, 0, 0.35);
  --grid: #232932;
}
* { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 0;
  background: var(--bg);
  color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  font-size: 13px;
  line-height: 1.55;
  -webkit-font-smoothing: antialiased;
  font-variant-numeric: tabular-nums;
}
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
.page {
  max-width: 1400px;
  margin: 0 auto;
  padding: 18px 20px 36px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

/* ---------- 页头：标题 + 副标题 + 右侧状态/按钮（同 ETF 份额看板 .hd） ---------- */
.hd {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  padding: 2px 2px 0;
}
.hd h1 {
  margin: 0;
  font-size: 22px;
  font-weight: 800;
  letter-spacing: -0.4px;
  display: flex;
  align-items: center;
  gap: 9px;
}
.hd h1 .dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--accent);
  flex: none;
  box-shadow: 0 0 0 3px rgba(26, 109, 212, 0.14);
}
.hd .sub {
  margin: 5px 0 0;
  font-size: 12.5px;
  color: var(--muted);
}
.hd-side {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 999px;
  background: var(--chip);
  border: 1px solid var(--border);
  font-size: 11.5px;
  color: var(--muted);
  white-space: nowrap;
}
.badge i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--accent);
  flex: none;
}
.btn-ghost, .reset-btn {
  border: 1px solid var(--border);
  background: var(--card);
  color: var(--text);
  font: inherit;
  font-size: 11.5px;
  padding: 5px 11px;
  border-radius: 7px;
  cursor: pointer;
  display: none;
  align-items: center;
  gap: 5px;
  transition: background 0.15s ease, border-color 0.15s ease;
}
.reset-btn.show { display: inline-flex; }
.btn-ghost:hover, .reset-btn:hover { background: var(--chip-on); border-color: var(--accent); }

/* ---------- 页签（同 ETF 份额看板 .viewtabs / .vtab） ---------- */
.top-bar {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  border-bottom: 1px solid var(--border);
  padding: 0 2px;
}
.sub-tabs { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; }
.sub-tab {
  position: relative;
  top: 1px;
  border: 1px solid transparent;
  border-bottom: none;
  background: transparent;
  color: var(--muted);
  padding: 8px 16px;
  border-radius: 9px 9px 0 0;
  font-family: inherit;
  font-size: 13px;
  font-weight: 700;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
  transition: color 0.16s ease, background 0.16s ease;
}
.sub-tab:hover { color: var(--text); }
.sub-tab.active { background: var(--card); border-color: var(--border); color: var(--text); }
.sub-tab.active::after {
  content: '';
  position: absolute;
  left: 12px;
  right: 12px;
  bottom: -1px;
  height: 2px;
  background: var(--accent);
  border-radius: 2px;
}

/* ---------- 卡片 ---------- */
.card {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  box-shadow: var(--shadow);
  padding: 14px 16px;
}
.card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}
.card-head > div { min-width: 0; }
.card-head h3 {
  margin: 0;
  font-size: 13.5px;
  font-weight: 700;
  letter-spacing: -0.1px;
  display: flex;
  align-items: center;
  gap: 6px;
}
.card-sub {
  margin: 3px 0 0;
  font-size: 11px;
  color: var(--muted);
  line-height: 1.6;
}

/* ---------- KPI 带（同 ETF 份额看板 .mgrid：1px 分隔的整条） ---------- */
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 1px;
  background: var(--border);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  box-shadow: var(--shadow);
  overflow: hidden;
}
.kpi-card {
  background: var(--card);
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.kpi-label { font-size: 11.5px; color: var(--muted); }
.kpi-val {
  font-size: 20px;
  font-weight: 800;
  letter-spacing: -0.4px;
  line-height: 1.3;
}
.kpi-val.up { color: var(--up); }
.kpi-val.down { color: var(--down); }
.kpi-sub { font-size: 10.5px; color: var(--muted); line-height: 1.5; }

/* ---------- 主图 ---------- */
.chart-card { padding: 14px 16px 10px; }
.chart-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 4px;
}
.chart-legend-note {
  font-size: 11px;
  color: var(--muted);
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}
.lg-dot {
  display: inline-block;
  width: 9px;
  height: 9px;
  border-radius: 2px;
  margin-right: 4px;
  vertical-align: -1px;
}
.cmp-mode-group {
  display: none;
  gap: 2px;
  flex-wrap: wrap;
  background: var(--chip);
  border-radius: 7px;
  padding: 2px;
}
.cmp-mode-group.show { display: inline-flex; }
.cmp-mode-btn {
  border: 0;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 11.5px;
  padding: 4px 10px;
  border-radius: 5px;
  cursor: pointer;
  white-space: nowrap;
  line-height: 1.5;
  transition: background 0.15s ease, color 0.15s ease;
}
.cmp-mode-btn:hover { color: var(--text); }
.cmp-mode-btn.active {
  background: var(--card);
  color: var(--text);
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(16, 24, 40, 0.10);
}
#mainChart { width: 100%; height: 490px; }

/* ---------- 阶段卡片 ---------- */
.phases-grid {
  display: grid;
  /* 默认视图下六个阶段卡必须同处一行（窄屏再逐级降列） */
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 10px;
}
@media (max-width: 1280px) { .phases-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
@media (max-width: 860px)  { .phases-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 600px)  { .phases-grid { grid-template-columns: 1fr; } }
.phase-card {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 11px 12px;
  box-shadow: var(--shadow);
  cursor: pointer;
  transition: transform 0.14s ease, border-color 0.14s ease, box-shadow 0.14s ease;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 8px;
}
.phase-card:hover { transform: translateY(-2px); border-color: var(--accent); }
.phase-card.active { border-color: var(--accent); box-shadow: 0 0 0 2px rgba(26, 109, 212, 0.22); }
.phase-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.phase-badge {
  font-size: 10.5px;
  font-weight: 700;
  padding: 2px 7px;
  border-radius: 999px;
  background: var(--card-soft);
  color: var(--sub);
  border: 1px solid var(--border);
}
.phase-card.tone-up .phase-badge { background: var(--up-bg); color: var(--up); border-color: transparent; }
.phase-card.tone-down .phase-badge { background: var(--down-bg); color: var(--down); border-color: transparent; }
.phase-card.tone-warm .phase-badge { background: var(--warm-bg); color: var(--warm); border-color: transparent; }
.phase-name { font-size: 13.5px; font-weight: 700; margin-top: 2px; }
.phase-list { margin: 0; padding-left: 16px; font-size: 11.5px; color: var(--sub); }
.phase-list li { margin: 2px 0; }
.phase-stats {
  display: flex;
  justify-content: space-between;
  border-top: 1px dashed var(--border);
  padding-top: 7px;
  font-size: 11px;
  color: var(--sub);
}
.phase-stats b { display: block; font-size: 13.5px; color: var(--text); margin-top: 1px; }
.phase-card.tone-up .phase-stats b { color: var(--up); }
.phase-card.tone-down .phase-stats b { color: var(--down); }

/* ---------- 三国对比表 ---------- */
.cmp-table-wrap {
  display: none;
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 4px 0 0;
  box-shadow: var(--shadow);
  overflow-x: auto;
}
.cmp-table-wrap.show { display: block; }
.cmp-table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
.cmp-table th,
.cmp-table td {
  padding: 9px 14px;
  text-align: left;
  border-bottom: 1px solid var(--border);
  white-space: nowrap;
}
.cmp-table th {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--muted);
  background: var(--card-soft);
}
.cmp-table tbody tr:last-child td { border-bottom: none; }
.cmp-table tbody tr:hover td { background: var(--card-soft); }

/* ---------- 数据源 + 脚注 ---------- */
.sources-card {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 12px 16px;
  font-size: 11.5px;
  color: var(--sub);
  line-height: 1.8;
  box-shadow: var(--shadow);
}
.sources-card b { color: var(--text); }
.footnote {
  font-size: 10.5px;
  color: var(--muted);
  text-align: right;
  padding: 0 2px;
  line-height: 1.6;
}

@media (max-width: 900px) {
  .page { padding: 12px 12px 24px; gap: 12px; }
  .hd h1 { font-size: 19px; }
  .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .sub-tab { padding: 7px 11px; font-size: 12px; }
  #mainChart { height: 380px; }
  .card { padding: 12px 13px; }
}
</style>
</head>
<body>
<div class="page">
  <header class="hd">
    <div>
      <h1><span class="dot"></span>房价周期面板</h1>
      <p class="sub">中国 40 年 / 美国 50 年 / 日本 70 年长期房价超级 K 线 · 口径与数据源见文末</p>
    </div>
    <div class="hd-side">
      <span class="badge"><i></i><span id="updatedNote"></span></span>
      <button class="reset-btn" id="resetZoomBtn" type="button">🔄 还原全区间</button>
    </div>
  </header>

  <div class="top-bar">
    <div class="sub-tabs" id="subTabs">
      <button class="sub-tab active" data-market="cn" type="button">🇨🇳 中国房价 40 年</button>
      <button class="sub-tab" data-market="us" type="button">🇺🇸 美国房价 50 年</button>
      <button class="sub-tab" data-market="jp" type="button">🇯🇵 日本房价 70 年</button>
      <button class="sub-tab" data-market="compare" type="button">🌐 三国周期对比</button>
    </div>
  </div>

  <div class="kpi-grid" id="kpiGrid"></div>

  <div class="card chart-card">
    <div class="card-head">
      <div>
        <h3 id="heroTitle"></h3>
        <p class="card-sub" id="heroSub"></p>
      </div>
      <div class="cmp-mode-group" id="cmpModeGroup">
        <button class="cmp-mode-btn active" data-mode="peak" type="button">以周期顶峰对齐（峰值=100）</button>
        <button class="cmp-mode-btn" data-mode="calendar" type="button">1988–2026 同步时间轴（1988=100）</button>
      </div>
    </div>
    <div class="chart-toolbar">
      <div class="chart-legend-note" id="legendNote"></div>
    </div>
    <div id="mainChart"></div>
  </div>

  <div class="phases-grid" id="phasesGrid"></div>

  <div class="cmp-table-wrap" id="cmpTableWrap">
    <table class="cmp-table">
      <thead>
        <tr>
          <th>市场</th>
          <th>统计区间</th>
          <th>指数基期</th>
          <th>泡沫/周期顶峰</th>
          <th>顶峰后最大回撤</th>
          <th>调整时长</th>
          <th>2026 年状态</th>
        </tr>
      </thead>
      <tbody id="cmpTableBody"></tbody>
    </table>
  </div>

  <div class="sources-card">
    <div><b>📎 数据源说明与权威口径链接：</b></div>
    <div>• <b>🇨🇳 中国房价 40 年（1988–2026，1998=100）</b>：参考 <a href="https://data.stats.gov.cn/" target="_blank" rel="noopener">国家统计局 · 商品住宅销售价格指数 ↗</a> 与历年全国商品房平均销售价格，按 1998 年房改市场化起点归一化整理。</div>
    <div>• <b>🇺🇸 美国房价 50 年（1975–2026，1980年3月=100）</b>：对应 <a href="https://fred.stlouisfed.org/series/USSTHPI" target="_blank" rel="noopener">FRED · FHFA 全交易住宅价格指数 (USSTHPI) ↗</a>（美国联邦住房金融局官方口径，2026 年 3 月指数 713.09）。</div>
    <div>• <b>🇯🇵 日本房价 70 年（1955–2026，1955=100）</b>：参考 <a href="https://www.reinet.or.jp/" target="_blank" rel="noopener">日本不动产研究所 (JREI) 市街地价格指数 ↗</a>、<a href="https://www.mlit.go.jp/totikensangyo/totikensangyo_fr4_000234.html" target="_blank" rel="noopener">日本国土交通省 (MLIT) 不动产价格指数 ↗</a> 及 <a href="https://data.bis.org/topics/SPP" target="_blank" rel="noopener">BIS 国际清算银行住宅价格数据库 ↗</a>。</div>
  </div>
  <div class="footnote" id="footnote"></div>
</div>

<script>
(function () {
  var RAW = __HOUSING_JSON__;
  var currentMarket = 'cn';
  var compareMode = 'peak';
  var activePhaseIdx = null;
  var chart = echarts.init(document.getElementById('mainChart'));
  var lastWide = chart.getWidth() >= 720;

  function isDark() {
    return document.documentElement.getAttribute('data-theme') === 'dark';
  }

  function themeColors() {
    var dark = isDark();
    return {
      text: dark ? '#d7dae0' : '#141b24',
      sub: dark ? '#9aa3b2' : '#5c6775',
      grid: dark ? '#232932' : '#eef2f7',
      axis: dark ? '#3b4354' : '#d9e0e9',
      up: dark ? '#ff6f5f' : '#d93a2b',
      down: dark ? '#3ecf8e' : '#0f8a5f',
      ma: dark ? '#f5a524' : '#b45309',
      tipBg: dark ? '#20242c' : '#ffffff',
      tipBorder: dark ? '#2c313a' : '#e2e7ee',
      evLine: dark ? 'rgba(148,163,184,0.42)' : 'rgba(100,116,139,0.45)',
      evBg: dark ? 'rgba(30,34,42,0.92)' : 'rgba(255,255,255,0.94)',
      evBorder: dark ? '#3b4354' : '#d9e0e9',
      areaHi: dark ? 'rgba(105,168,255,0.14)' : 'rgba(26,109,212,0.10)'
    };
  }

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  function calcMA(series, period) {
    var out = [];
    for (var i = 0; i < series.length; i++) {
      if (i < period - 1) {
        out.push(null);
        continue;
      }
      var sum = 0;
      for (var j = 0; j < period; j++) sum += series[i - j][2];
      out.push(Number((sum / period).toFixed(2)));
    }
    return out;
  }

  function findPhase(phases, year) {
    var y = parseInt(year, 10);
    for (var i = 0; i < phases.length; i++) {
      var a = parseInt(phases[i].range[0], 10);
      var b = parseInt(phases[i].range[1], 10);
      if (y >= a && y <= b) return phases[i];
    }
    return null;
  }

  function renderKPIs(kpis) {
    var host = document.getElementById('kpiGrid');
    host.innerHTML = kpis.map(function (k) {
      var cls = k.tone === 'up' ? ' up' : (k.tone === 'down' ? ' down' : '');
      return '<div class="kpi-card">' +
        '<div class="kpi-label">' + esc(k.label) + '</div>' +
        '<div class="kpi-val' + cls + '">' + esc(k.value) + '</div>' +
        '<div class="kpi-sub">' + esc(k.sub) + '</div>' +
      '</div>';
    }).join('');
  }

  function renderPhases(m) {
    var host = document.getElementById('phasesGrid');
    host.style.display = 'grid';
    host.innerHTML = m.phases.map(function (p, idx) {
      var tone = p.tone ? (' tone-' + p.tone) : '';
      var act = (activePhaseIdx === idx) ? ' active' : '';
      var pts = (p.points || []).map(function (t) { return '<li>' + esc(t) + '</li>'; }).join('');
      return '<div class="phase-card' + tone + act + '" data-pidx="' + idx + '" title="点击聚焦图表该阶段区间">' +
        '<div>' +
          '<div class="phase-top"><span class="phase-badge">' + ('①②③④⑤⑥'.charAt(Math.max(0, (p.index || 1) - 1)) || String(p.index)) + ' ' + esc(p.range[0]) + '–' + esc(p.range[1]) + '</span></div>' +
          '<div class="phase-name">' + esc(p.name) + '</div>' +
          '<ul class="phase-list">' + pts + '</ul>' +
        '</div>' +
        '<div class="phase-stats">' +
          '<div>年均涨幅<b>' + esc(p.cagr) + '</b></div>' +
          '<div style="text-align:right">累计涨幅<b>' + esc(p.cum) + '</b></div>' +
        '</div>' +
      '</div>';
    }).join('');

    host.querySelectorAll('.phase-card').forEach(function (el) {
      el.addEventListener('click', function () {
        var idx = parseInt(this.getAttribute('data-pidx'), 10);
        if (activePhaseIdx === idx) {
          activePhaseIdx = null;
        } else {
          activePhaseIdx = idx;
        }
        renderSingleMarket(currentMarket);
      });
    });
  }

  function renderSingleMarket(key) {
    var m = RAW.markets[key];
    if (!m) return;
    var tc = themeColors();
    var series = m.series;
    var years = series.map(function (r) { return r[0]; });
    var ohlc = series.map(function (r) { return [r[1], r[2], r[3], r[4]]; });
    var ma10 = calcMA(series, 10);
    var evMap = {};
    (m.events || []).forEach(function (ev) { evMap[ev.year] = ev; });

    document.getElementById('heroTitle').textContent = m.flag + ' ' + m.title;
    document.getElementById('heroSub').textContent = m.subtitle + ' · 点击下方阶段卡片可快速聚焦对应周期';
    document.getElementById('cmpModeGroup').classList.remove('show');
    document.getElementById('cmpTableWrap').classList.remove('show');
    document.getElementById('resetZoomBtn').classList.toggle('show', activePhaseIdx !== null);
    document.getElementById('legendNote').innerHTML =
      '<span><i class="lg-dot" style="background:' + tc.up + '"></i>上涨K线</span>' +
      '<span><i class="lg-dot" style="background:' + tc.down + '"></i>下跌K线</span>' +
      '<span><i class="lg-dot" style="background:' + tc.ma + ';height:3px;vertical-align:3px"></i>长期趋势线（10年均线）</span>' +
      '<span>💡 滚轮可缩放，点击下方周期卡片高亮对应区间</span>';

    renderKPIs(m.kpis);
    renderPhases(m);

    // 关键历史事件标注（上下错位，避免相互遮挡）
    var maxHigh = 0;
    series.forEach(function (r) { if (r[4] > maxHigh) maxHigh = r[4]; });
    var markPoints = [];
    var markLines = [];
    // 窄屏下 12 个事件标签必然互相压盖：只保留定位点，标签交给 tooltip
    var showEvLabel = (chart.getWidth() || 900) >= 720;
    (m.events || []).forEach(function (ev, i) {
      var idx = years.indexOf(ev.year);
      if (idx < 0) return;
      var highVal = series[idx][4];
      var offsetY = (i % 2 === 0) ? -28 : -54;
      markPoints.push({
        name: ev.title,
        coord: [ev.year, highVal],
        symbol: 'circle',
        symbolSize: 7,
        itemStyle: { color: tc.text, borderColor: tc.tipBg, borderWidth: 1.5 },
        label: {
          show: showEvLabel,
          position: 'top',
          distance: Math.abs(offsetY) - 18,
          formatter: ev.title,
          fontSize: 11,
          fontWeight: 600,
          color: tc.text,
          backgroundColor: tc.evBg,
          borderColor: tc.evBorder,
          borderWidth: 1,
          borderRadius: 4,
          padding: [3, 6]
        }
      });
      markLines.push({
        xAxis: ev.year,
        lineStyle: { type: 'dashed', color: tc.evLine, width: 1 },
        label: { show: false }
      });
    });

    // 若选中了某个阶段卡片，计算区间高亮与缩放范围
    var markAreas = [];
    var dzStart = 0, dzEnd = 100;
    if (activePhaseIdx !== null && m.phases[activePhaseIdx]) {
      var ph = m.phases[activePhaseIdx];
      var i0 = Math.max(0, years.indexOf(ph.range[0]));
      var i1 = years.indexOf(ph.range[1]);
      if (i1 < 0) i1 = years.length - 1;
      markAreas.push([
        { xAxis: years[i0], itemStyle: { color: tc.areaHi } },
        { xAxis: years[i1] }
      ]);
      var pad = Math.max(2, Math.round(years.length * 0.06));
      dzStart = Math.max(0, ((i0 - pad) / (years.length - 1)) * 100);
      dzEnd = Math.min(100, ((i1 + pad) / (years.length - 1)) * 100);
    }

    var option = {
      animationDuration: 360,
      backgroundColor: 'transparent',
      grid: { left: 56, right: 24, top: 64, bottom: 64 },
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'cross', lineStyle: { color: tc.sub, type: 'dashed' } },
        backgroundColor: tc.tipBg,
        borderColor: tc.tipBorder,
        borderWidth: 1,
        textStyle: { color: tc.text, fontSize: 12 },
        formatter: function (params) {
          if (!params || !params.length) return '';
          var yr = params[0].axisValue;
          var idx = years.indexOf(yr);
          if (idx < 0) return '';
          var row = series[idx];
          var o = row[1], c = row[2], l = row[3], h = row[4];
          var pct = o > 0 ? ((c - o) / o * 100) : 0;
          var pCol = pct >= 0 ? tc.up : tc.down;
          var pTxt = (pct >= 0 ? '+' : '') + pct.toFixed(2) + '%';
          var maVal = ma10[idx];
          var ph = findPhase(m.phases, yr);
          var ev = evMap[yr];
          var html = '<div style="font-weight:700;font-size:13px;margin-bottom:4px">' + esc(yr) + ' 年' +
            (ph ? (' <span style="font-weight:500;color:' + tc.sub + '">· ' + esc(ph.name) + '</span>') : '') + '</div>' +
            '<div>当年涨跌：<b style="color:' + pCol + '">' + pTxt + '</b></div>' +
            '<div style="color:' + tc.sub + ';margin-top:2px">开 ' + o + ' &nbsp;|&nbsp; 高 ' + h + ' &nbsp;|&nbsp; 低 ' + l + ' &nbsp;|&nbsp; 收 <b style="color:' + tc.text + '">' + c + '</b></div>';
          if (maVal != null) {
            var dev = ((c - maVal) / maVal * 100).toFixed(1);
            html += '<div style="color:' + tc.sub + '">10年均线：' + maVal + '（偏离 ' + (Number(dev) >= 0 ? '+' : '') + dev + '%）</div>';
          }
          if (ev) {
            html += '<div style="margin-top:6px;padding-top:5px;border-top:1px dashed ' + tc.tipBorder + ';max-width:260px;white-space:normal">' +
              '<b style="color:' + tc.up + '">📌 ' + esc(ev.title) + '</b><br>' +
              '<span style="color:' + tc.sub + '">' + esc(ev.desc) + '</span></div>';
          }
          return html;
        }
      },
      xAxis: {
        type: 'category',
        data: years,
        boundaryGap: true,
        axisLine: { lineStyle: { color: tc.axis } },
        axisLabel: { color: tc.sub, fontSize: 11 }
      },
      yAxis: {
        type: 'value',
        name: m.unit + ' (' + m.base_label + ')',
        nameTextStyle: { color: tc.sub, fontSize: 11, padding: [0, 0, 0, 12] },
        scale: true,
        max: function (v) { return Math.ceil(v.max * 1.16); },
        axisLabel: { color: tc.sub, fontSize: 11 },
        splitLine: { lineStyle: { color: tc.grid, type: 'solid', width: 1 } }
      },
      dataZoom: [
        { type: 'inside', start: dzStart, end: dzEnd },
        {
          type: 'slider',
          height: 20,
          bottom: 12,
          start: dzStart,
          end: dzEnd,
          borderColor: tc.grid,
          textStyle: { color: tc.sub }
        }
      ],
      series: [
        {
          name: '年度K线',
          type: 'candlestick',
          data: ohlc,
          itemStyle: {
            color: tc.up,
            color0: tc.down,
            borderColor: tc.up,
            borderColor0: tc.down
          },
          markPoint: { data: markPoints, animation: false },
          markLine: { silent: true, symbol: 'none', data: markLines, animation: false },
          markArea: { silent: true, data: markAreas, animation: false }
        },
        {
          name: '长期趋势线(10年均线)',
          type: 'line',
          data: ma10,
          smooth: true,
          showSymbol: false,
          lineStyle: { color: tc.ma, width: 2 },
          z: 5
        }
      ]
    };

    chart.clear();
    chart.setOption(option, true);
  }

  function renderCompare() {
    var tc = themeColors();
    var cn = RAW.markets.cn, us = RAW.markets.us, jp = RAW.markets.jp;
    document.getElementById('heroTitle').textContent = '🌐 中 / 美 / 日 房价周期对比';
    document.getElementById('heroSub').textContent = compareMode === 'peak'
      ? '以三轮泡沫/周期顶峰（日本 1990 / 美国 2006 / 中国 2021）为 T=0 且峰值=100 对齐，直观比较见顶前后走势'
      : '1988–2026 同步自然年时间轴，以 1988 年收盘=100 归一化对比三国长期表现';
    document.getElementById('cmpModeGroup').classList.add('show');
    document.getElementById('cmpTableWrap').classList.add('show');
    document.getElementById('phasesGrid').style.display = 'none';
    document.getElementById('resetZoomBtn').classList.remove('show');

    var cCN = isDark() ? '#f87171' : '#d93025';
    var cUS = isDark() ? '#60a5fa' : '#1a73e8';
    var cJP = isDark() ? '#fbbf24' : '#d97706';

    document.getElementById('legendNote').innerHTML =
      '<span><i class="lg-dot" style="background:' + cCN + '"></i>🇨🇳 中国（顶峰 2021）</span>' +
      '<span><i class="lg-dot" style="background:' + cUS + '"></i>🇺🇸 美国（次贷顶峰 2006）</span>' +
      '<span><i class="lg-dot" style="background:' + cJP + '"></i>🇯🇵 日本（泡沫顶峰 1990）</span>';

    renderKPIs([
      { label: '🇯🇵 日本顶峰后最大回撤', value: '-75.9%', sub: '1990 顶峰 → 2012 谷底（历时 22 年）', tone: 'down' },
      { label: '🇺🇸 美国顶峰后最大回撤', value: '-32.4%', sub: '2006 顶峰 → 2012 谷底（历时 6 年）', tone: 'down' },
      { label: '🇨🇳 中国当前较顶峰回撤', value: '-35.2%', sub: '2021 收盘 → 2026（已调整 5 年）', tone: 'down' },
      { label: '🇺🇸 美国最新 vs 2006 顶峰', value: '+47.9%', sub: '2026 年 713.09 远超 2006 年高点', tone: 'up' }
    ]);

    var xLabels = [], sCN = [], sUS = [], sJP = [];
    if (compareMode === 'peak') {
      function alignPeak(m, peakYear) {
        var map = {};
        m.series.forEach(function (r) { map[parseInt(r[0], 10)] = r[2]; });
        var base = map[peakYear];
        var out = [];
        for (var off = -15; off <= 36; off++) {
          var v = map[peakYear + off];
          out.push(v != null && base ? Number((v / base * 100).toFixed(1)) : null);
        }
        return out;
      }
      for (var off = -15; off <= 36; off++) {
        xLabels.push(off === 0 ? 'T=0(顶峰)' : (off > 0 ? 'T+' + off + '年' : 'T' + off + '年'));
      }
      sCN = alignPeak(cn, 2021);
      sUS = alignPeak(us, 2006);
      sJP = alignPeak(jp, 1990);
    } else {
      function alignYear(m, baseYear) {
        var map = {};
        m.series.forEach(function (r) { map[parseInt(r[0], 10)] = r[2]; });
        var base = map[baseYear];
        var out = [];
        for (var y = 1988; y <= 2026; y++) {
          var v = map[y];
          out.push(v != null && base ? Number((v / base * 100).toFixed(1)) : null);
        }
        return out;
      }
      for (var y = 1988; y <= 2026; y++) xLabels.push(String(y));
      sCN = alignYear(cn, 1988);
      sUS = alignYear(us, 1988);
      sJP = alignYear(jp, 1988);
    }

    var option = {
      animationDuration: 360,
      backgroundColor: 'transparent',
      grid: { left: 56, right: 24, top: 38, bottom: 56 },
      tooltip: {
        trigger: 'axis',
        backgroundColor: tc.tipBg,
        borderColor: tc.tipBorder,
        borderWidth: 1,
        textStyle: { color: tc.text, fontSize: 12 }
      },
      xAxis: {
        type: 'category',
        data: xLabels,
        axisLine: { lineStyle: { color: tc.axis } },
        axisLabel: { color: tc.sub, fontSize: 11 }
      },
      yAxis: {
        type: 'value',
        name: compareMode === 'peak' ? '指数（顶峰年=100）' : '指数（1988年=100）',
        nameTextStyle: { color: tc.sub, fontSize: 11, padding: [0, 0, 0, 10] },
        axisLabel: { color: tc.sub, fontSize: 11 },
        splitLine: { lineStyle: { color: tc.grid, type: 'solid', width: 1 } }
      },
      dataZoom: [
        { type: 'inside', start: 0, end: 100 },
        { type: 'slider', height: 20, bottom: 10, borderColor: tc.grid, textStyle: { color: tc.sub } }
      ],
      series: [
        {
          name: '🇨🇳 中国',
          type: 'line',
          data: sCN,
          smooth: 0.2,
          symbolSize: 5,
          lineStyle: { color: cCN, width: 2.6 },
          itemStyle: { color: cCN },
          markLine: compareMode === 'peak' ? {
            silent: true,
            symbol: 'none',
            data: [
              { xAxis: 'T=0(顶峰)', lineStyle: { type: 'dashed', color: tc.sub, width: 1.3 }, label: { formatter: '周期顶峰', color: tc.text } },
              { yAxis: 100, lineStyle: { type: 'dotted', color: tc.axis }, label: { show: false } }
            ]
          } : undefined
        },
        {
          name: '🇺🇸 美国',
          type: 'line',
          data: sUS,
          smooth: 0.2,
          symbolSize: 5,
          lineStyle: { color: cUS, width: 2.6 },
          itemStyle: { color: cUS }
        },
        {
          name: '🇯🇵 日本',
          type: 'line',
          data: sJP,
          smooth: 0.2,
          symbolSize: 5,
          lineStyle: { color: cJP, width: 2.6 },
          itemStyle: { color: cJP }
        }
      ]
    };

    chart.clear();
    chart.setOption(option, true);

    document.getElementById('cmpTableBody').innerHTML = [
      ['🇨🇳 中国', '1988–2026（约40年）', '1998年=100', '2021 年（约 845）', '较峰值约 -35%~-39%', '2021 至今（5年）', '核心区企稳分化，寻找新平衡'],
      ['🇺🇸 美国', '1975–2026（约50年）', '1980年3月=100', '2006 年（次贷前 495）', '2006→2012 约 -32%~-36%', '6 年（2012 探底）', '713.09 续创历史新高（超 2006 年 +48%）'],
      ['🇯🇵 日本', '1955–2026（约70年）', '1955年=100', '1990 年（约 1,800）', '1990→2012 约 -76%', '22 年（2012 探底）', '约 613，东京核心区复苏、地方持续分化']
    ].map(function (r) {
      return '<tr>' + r.map(function (c, i) { return '<td>' + (i === 0 ? '<b>' + esc(c) + '</b>' : esc(c)) + '</td>'; }).join('') + '</tr>';
    }).join('');
  }

  function renderCurrent() {
    if (currentMarket === 'compare') renderCompare();
    else renderSingleMarket(currentMarket);
  }

  // 事件绑定
  document.getElementById('subTabs').addEventListener('click', function (ev) {
    var btn = ev.target && ev.target.closest ? ev.target.closest('.sub-tab') : null;
    if (!btn) return;
    var m = btn.getAttribute('data-market');
    if (!m || m === currentMarket) return;
    currentMarket = m;
    activePhaseIdx = null;
    document.querySelectorAll('.sub-tab').forEach(function (b) {
      b.classList.toggle('active', b.getAttribute('data-market') === m);
    });
    renderCurrent();
  });

  document.getElementById('cmpModeGroup').addEventListener('click', function (ev) {
    var btn = ev.target && ev.target.closest ? ev.target.closest('.cmp-mode-btn') : null;
    if (!btn) return;
    var mode = btn.getAttribute('data-mode');
    if (!mode || mode === compareMode) return;
    compareMode = mode;
    document.querySelectorAll('.cmp-mode-btn').forEach(function (b) {
      b.classList.toggle('active', b.getAttribute('data-mode') === mode);
    });
    renderCompare();
  });

  document.getElementById('resetZoomBtn').addEventListener('click', function () {
    activePhaseIdx = null;
    renderCurrent();
  });

  window.addEventListener('message', function (ev) {
    var d = ev && ev.data;
    if (d && d.type === 'cftc-theme' && (d.theme === 'dark' || d.theme === 'light')) {
      document.documentElement.setAttribute('data-theme', d.theme);
      renderCurrent();
    }
  });

  window.addEventListener('resize', function () {
    chart.resize();
    // 跨过 720px 阈值时重建，让事件标签显隐跟随宽度
    var wide = chart.getWidth() >= 720;
    if (wide !== lastWide) { lastWide = wide; renderCurrent(); }
  });

  document.getElementById('updatedNote').textContent = '数据基准: ' + (RAW.updated_at || '');
  document.getElementById('footnote').textContent = RAW.note || '';
  renderCurrent();
})();
</script>
</body>
</html>
"""


def generate_housing_dashboard(data_path: str = DATA_FILE, out_path: str = OUTPUT_HTML) -> str:
    with open(data_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    safe_json = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html_out = HTML_TEMPLATE.replace("__HOUSING_JSON__", safe_json)

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    tmp_path = out_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(html_out)
    os.replace(tmp_path, out_path)
    print(f"✅ 房价超级 K 线面板已生成: {out_path}（{len(html_out):,} 字符）")
    return out_path


def main() -> int:
    if not os.path.exists(DATA_FILE):
        print(f"❌ 未找到数据文件: {DATA_FILE}", file=sys.stderr)
        return 1
    generate_housing_dashboard()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
