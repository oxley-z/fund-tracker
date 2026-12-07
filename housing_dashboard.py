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
  --bg: #f6f8fa;
  --card: #ffffff;
  --card-soft: #f1f4f8;
  --border: #e2e6ec;
  --text: #1f2328;
  --sub: #59636e;
  --muted: #848d97;
  --accent: #1a73e8;
  --up: #d93025;
  --up-bg: rgba(217, 48, 37, 0.10);
  --down: #188038;
  --down-bg: rgba(24, 128, 56, 0.10);
  --warm: #b45309;
  --warm-bg: rgba(217, 119, 6, 0.11);
  --shadow: 0 2px 10px rgba(15, 23, 42, 0.05);
}
[data-theme="dark"] {
  --bg: #16181d;
  --card: #1e222a;
  --card-soft: #262b35;
  --border: #323846;
  --text: #e6edf3;
  --sub: #a9b4c2;
  --muted: #7d8795;
  --accent: #4a9eff;
  --up: #f87171;
  --up-bg: rgba(248, 113, 113, 0.15);
  --down: #34d399;
  --down-bg: rgba(52, 211, 153, 0.15);
  --warm: #fbbf24;
  --warm-bg: rgba(251, 191, 36, 0.15);
  --shadow: 0 2px 12px rgba(0, 0, 0, 0.32);
}
* { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 0;
  background: var(--bg);
  color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  font-size: 13px;
  line-height: 1.5;
  -webkit-font-smoothing: antialiased;
}
.page {
  max-width: 1680px;
  margin: 0 auto;
  padding: 16px 20px 28px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
/* 顶栏与子标签 */
.top-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 10px 14px;
  box-shadow: var(--shadow);
}
.sub-tabs {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.sub-tab {
  border: 1px solid var(--border);
  background: var(--card-soft);
  color: var(--text);
  padding: 7px 14px;
  border-radius: 8px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.15s ease;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.sub-tab:hover {
  border-color: var(--accent);
  color: var(--accent);
}
.sub-tab.active {
  background: var(--accent);
  border-color: var(--accent);
  color: #ffffff;
  box-shadow: 0 2px 8px rgba(26, 115, 232, 0.25);
}
.top-meta {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 12px;
  color: var(--sub);
}
.reset-btn {
  border: 1px solid var(--border);
  background: var(--card-soft);
  color: var(--text);
  padding: 4px 10px;
  border-radius: 6px;
  font-size: 12px;
  cursor: pointer;
  display: none;
}
.reset-btn.show { display: inline-flex; align-items: center; gap: 4px; }
.reset-btn:hover { border-color: var(--accent); color: var(--accent); }

/* 标题 + KPI */
.hero-header {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 2px 2px 0;
}
.hero-title {
  margin: 0;
  font-size: 20px;
  font-weight: 700;
  letter-spacing: 0.2px;
}
.hero-sub {
  font-size: 12.5px;
  color: var(--sub);
}
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}
.kpi-card {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px 14px;
  box-shadow: var(--shadow);
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.kpi-label {
  font-size: 12px;
  color: var(--sub);
}
.kpi-val {
  font-size: 22px;
  font-weight: 700;
  letter-spacing: -0.3px;
}
.kpi-val.up { color: var(--up); }
.kpi-val.down { color: var(--down); }
.kpi-sub {
  font-size: 11.5px;
  color: var(--muted);
}

/* 主图卡片 */
.chart-card {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 14px 14px 10px;
  box-shadow: var(--shadow);
}
.chart-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 6px;
}
.chart-legend-note {
  font-size: 12px;
  color: var(--sub);
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}
.lg-dot {
  display: inline-block;
  width: 10px;
  height: 10px;
  border-radius: 2px;
  margin-right: 4px;
  vertical-align: -1px;
}
.cmp-mode-group {
  display: none;
  gap: 6px;
  flex-wrap: wrap;
}
.cmp-mode-group.show { display: inline-flex; }
.cmp-mode-btn {
  border: 1px solid var(--border);
  background: var(--card-soft);
  color: var(--text);
  padding: 4px 10px;
  border-radius: 6px;
  font-size: 12px;
  cursor: pointer;
}
.cmp-mode-btn.active {
  background: var(--accent);
  border-color: var(--accent);
  color: #fff;
}
#mainChart {
  width: 100%;
  height: 490px;
}

/* 阶段卡片网格 */
.phases-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 10px;
}
.phase-card {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 11px 12px;
  box-shadow: var(--shadow);
  cursor: pointer;
  transition: transform 0.14s ease, border-color 0.14s ease, box-shadow 0.14s ease;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 8px;
}
.phase-card:hover {
  transform: translateY(-2px);
  border-color: var(--accent);
}
.phase-card.active {
  border-color: var(--accent);
  box-shadow: 0 0 0 2px rgba(26, 115, 232, 0.22);
}
.phase-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.phase-badge {
  font-size: 11px;
  font-weight: 700;
  padding: 2px 7px;
  border-radius: 999px;
  background: var(--card-soft);
  color: var(--sub);
}
.phase-card.tone-up .phase-badge { background: var(--up-bg); color: var(--up); }
.phase-card.tone-down .phase-badge { background: var(--down-bg); color: var(--down); }
.phase-card.tone-warm .phase-badge { background: var(--warm-bg); color: var(--warm); }
.phase-name {
  font-size: 14px;
  font-weight: 700;
  margin-top: 2px;
}
.phase-list {
  margin: 0;
  padding-left: 16px;
  font-size: 12px;
  color: var(--sub);
}
.phase-list li { margin: 2px 0; }
.phase-stats {
  display: flex;
  justify-content: space-between;
  border-top: 1px dashed var(--border);
  padding-top: 7px;
  font-size: 11.5px;
  color: var(--sub);
}
.phase-stats b {
  display: block;
  font-size: 13.5px;
  color: var(--text);
  margin-top: 1px;
}
.phase-card.tone-up .phase-stats b { color: var(--up); }
.phase-card.tone-down .phase-stats b { color: var(--down); }

/* 三国对比摘要表 */
.cmp-table-wrap {
  display: none;
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 12px 14px;
  box-shadow: var(--shadow);
  overflow-x: auto;
}
.cmp-table-wrap.show { display: block; }
.cmp-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}
.cmp-table th, .cmp-table td {
  padding: 9px 10px;
  text-align: left;
  border-bottom: 1px solid var(--border);
  white-space: nowrap;
}
.cmp-table th {
  color: var(--sub);
  font-weight: 600;
  background: var(--card-soft);
}
.cmp-table tr:last-child td { border-bottom: none; }
.footnote {
  font-size: 11.5px;
  color: var(--muted);
  text-align: right;
  padding: 0 2px;
}

@media (max-width: 900px) {
  .page { padding: 10px 10px 22px; }
  .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  #mainChart { height: 390px; }
}
</style>
</head>
<body>
<div class="page">
  <div class="top-bar">
    <div class="sub-tabs" id="subTabs">
      <button class="sub-tab active" data-market="cn" type="button">🇨🇳 中国房价 40 年</button>
      <button class="sub-tab" data-market="us" type="button">🇺🇸 美国房价 50 年</button>
      <button class="sub-tab" data-market="jp" type="button">🇯🇵 日本房价 70 年</button>
      <button class="sub-tab" data-market="compare" type="button">🌐 三国周期对比</button>
    </div>
    <div class="top-meta">
      <button class="reset-btn" id="resetZoomBtn" type="button">🔄 还原全区间</button>
      <span id="updatedNote"></span>
    </div>
  </div>

  <div class="hero-header">
    <h1 class="hero-title" id="heroTitle"></h1>
    <div class="hero-sub" id="heroSub"></div>
  </div>

  <div class="kpi-grid" id="kpiGrid"></div>

  <div class="chart-card">
    <div class="chart-toolbar">
      <div class="chart-legend-note" id="legendNote"></div>
      <div class="cmp-mode-group" id="cmpModeGroup">
        <button class="cmp-mode-btn active" data-mode="peak" type="button">以周期顶峰对齐（峰值=100）</button>
        <button class="cmp-mode-btn" data-mode="calendar" type="button">1988–2026 同步时间轴（1988=100）</button>
      </div>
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

  <div class="footnote" id="footnote"></div>
</div>

<script>
(function () {
  var RAW = __HOUSING_JSON__;
  var currentMarket = 'cn';
  var compareMode = 'peak';
  var activePhaseIdx = null;
  var chart = echarts.init(document.getElementById('mainChart'));

  function isDark() {
    return document.documentElement.getAttribute('data-theme') === 'dark';
  }

  function themeColors() {
    var dark = isDark();
    return {
      text: dark ? '#e6edf3' : '#1f2328',
      sub: dark ? '#a9b4c2' : '#59636e',
      grid: dark ? '#2f3542' : '#e6eaf0',
      axis: dark ? '#454e5e' : '#cbd5e1',
      up: dark ? '#f87171' : '#d93025',
      down: dark ? '#34d399' : '#188038',
      ma: dark ? '#fbbf24' : '#78350f',
      tipBg: dark ? '#222733' : '#ffffff',
      tipBorder: dark ? '#3b4354' : '#d8dee6',
      evLine: dark ? 'rgba(148,163,184,0.42)' : 'rgba(100,116,139,0.45)',
      evBg: dark ? 'rgba(30,34,42,0.92)' : 'rgba(255,255,255,0.94)',
      evBorder: dark ? '#475569' : '#cbd5e1',
      areaHi: dark ? 'rgba(74,158,255,0.14)' : 'rgba(26,115,232,0.10)'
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
          show: true,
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
        splitLine: { lineStyle: { color: tc.grid, type: 'dashed' } }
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
        splitLine: { lineStyle: { color: tc.grid, type: 'dashed' } }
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
