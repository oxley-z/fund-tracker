#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
美联储利率周期与全球主要指数走势对比看板生成器

输出：
  - data/fed_rate_cycle.json      美联储利率阶梯 + 10 大全球指数周频历史缓存
  - web/fed_rate_dashboard.html   可独立打开或嵌入 main.py 的交互式双轴看板

数据源：
  1. 美联储联邦基金目标利率上限：内置 2000–2026 FOMC 历次议息决议精确基准表
     + FRED 官方日频序列 (DFEDTARU) 自动增量同步 + 东财宏观利率兜底。
  2. 全球主要指数周频历史（2000–至今）：Yahoo Finance v8 chart API 与东方财富
     push2his 双源互备，失败时自动沿用本地缓存。
"""

from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(BASE_DIR, "data", "fed_rate_cycle.json")
OUTPUT_HTML = os.path.join(BASE_DIR, "web", "fed_rate_dashboard.html")
BEIJING_TZ = timezone(timedelta(hours=8))

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

# ============================================================================
# 1. 美联储联邦基金利率目标上限（2000–2026）精确历史基准表
#    每条：[生效日期 YYYY-MM-DD, 目标利率上限(%), 变动说明]
#    说明：2008-12 之前为单一目标利率；2008-12 起为目标区间上限（如 0.00-0.25% 记 0.25）。
# ============================================================================
FOMC_BASE_STEPS: list[tuple[str, float, str]] = [
    ("2000-01-01", 5.50, "2000年初基准利率"),
    ("2000-02-02", 5.75, "+25bp 抑制科网过热"),
    ("2000-03-21", 6.00, "+25bp 抑制经济过热"),
    ("2000-05-16", 6.50, "+50bp 科网泡沫期顶点"),
    ("2001-01-03", 6.00, "-50bp 互联网泡沫破裂紧急降息"),
    ("2001-01-31", 5.50, "-50bp 经济放缓连续降息"),
    ("2001-03-20", 5.00, "-50bp"),
    ("2001-04-18", 4.50, "-50bp 会议间紧急降息"),
    ("2001-05-15", 4.00, "-50bp"),
    ("2001-06-27", 3.75, "-25bp"),
    ("2001-08-21", 3.50, "-25bp"),
    ("2001-09-17", 3.00, "-50bp 9·11事件紧急降息"),
    ("2001-10-02", 2.50, "-50bp"),
    ("2001-11-06", 2.00, "-50bp"),
    ("2001-12-11", 1.75, "-25bp"),
    ("2002-11-06", 1.25, "-50bp 复苏乏力"),
    ("2003-06-25", 1.00, "-25bp 防范通缩（45年低点）"),
    ("2004-06-30", 1.25, "+25bp 开启17连加息周期"),
    ("2004-08-10", 1.50, "+25bp"),
    ("2004-09-21", 1.75, "+25bp"),
    ("2004-11-10", 2.00, "+25bp"),
    ("2004-12-14", 2.25, "+25bp"),
    ("2005-02-02", 2.50, "+25bp"),
    ("2005-03-22", 2.75, "+25bp"),
    ("2005-05-03", 3.00, "+25bp"),
    ("2005-06-30", 3.25, "+25bp"),
    ("2005-08-09", 3.50, "+25bp"),
    ("2005-09-20", 3.75, "+25bp"),
    ("2005-11-01", 4.00, "+25bp"),
    ("2005-12-13", 4.25, "+25bp"),
    ("2006-01-31", 4.50, "+25bp"),
    ("2006-03-28", 4.75, "+25bp 伯南克首加"),
    ("2006-05-10", 5.00, "+25bp"),
    ("2006-06-29", 5.25, "+25bp 地产泡沫期顶点"),
    ("2007-09-18", 4.75, "-50bp 次贷危机爆发首降"),
    ("2007-10-31", 4.50, "-25bp"),
    ("2007-12-11", 4.25, "-25bp"),
    ("2008-01-22", 3.50, "-75bp 紧急降息救市"),
    ("2008-01-30", 3.00, "-50bp"),
    ("2008-03-18", 2.25, "-75bp 贝尔斯登危机"),
    ("2008-04-30", 2.00, "-25bp"),
    ("2008-10-08", 1.50, "-50bp 雷曼破产全球联手降息"),
    ("2008-10-29", 1.00, "-50bp"),
    ("2008-12-16", 0.25, "-75bp 降至零利率(0~0.25%)+QE1"),
    ("2015-12-16", 0.50, "+25bp 退出QE后首次加息"),
    ("2016-12-14", 0.75, "+25bp"),
    ("2017-03-15", 1.00, "+25bp"),
    ("2017-06-14", 1.25, "+25bp"),
    ("2017-12-13", 1.50, "+25bp 同步启动缩表"),
    ("2018-03-21", 1.75, "+25bp 鲍威尔首加"),
    ("2018-06-13", 2.00, "+25bp"),
    ("2018-09-26", 2.25, "+25bp"),
    ("2018-12-19", 2.50, "+25bp 本轮加息顶点"),
    ("2019-07-31", 2.25, "-25bp 贸易摩擦预防式首降"),
    ("2019-09-18", 2.00, "-25bp 预防式二连降"),
    ("2019-10-30", 1.75, "-25bp 预防式三连降"),
    ("2020-03-03", 1.25, "-50bp 新冠疫情紧急降息"),
    ("2020-03-15", 0.25, "-100bp 紧急降至零利率+无限QE"),
    ("2022-03-16", 0.50, "+25bp 启动40年最快加息周期"),
    ("2022-05-04", 1.00, "+50bp 抗击高通胀"),
    ("2022-06-15", 1.75, "+75bp 1994年以来最大单次加息"),
    ("2022-07-27", 2.50, "+75bp"),
    ("2022-09-21", 3.25, "+75bp"),
    ("2022-11-02", 4.00, "+75bp 连续四次75bp"),
    ("2022-12-14", 4.50, "+50bp 放缓加息步伐"),
    ("2023-02-01", 4.75, "+25bp"),
    ("2023-03-22", 5.00, "+25bp 硅谷银行风波后仍加息"),
    ("2023-05-03", 5.25, "+25bp"),
    ("2023-07-26", 5.50, "+25bp 22年新高顶点(5.25-5.50%)"),
    ("2024-09-18", 5.00, "-50bp 通胀回落与就业降温首降"),
    ("2024-11-07", 4.75, "-25bp 延续降息"),
    ("2024-12-18", 4.50, "-25bp 2024年累计降息100bp"),
    ("2025-09-17", 4.25, "-25bp 就业放缓重启降息"),
    ("2025-10-29", 4.00, "-25bp 延续预防性降息"),
    ("2025-12-10", 3.75, "-25bp 2025年累计降息75bp"),
    ("2026-09-16", 4.00, "+25bp 通胀黏性偏高重启加息(3.75-4.00%)"),
    ("2026-12-09", 4.25, "+25bp 年内二次加息至4.00-4.25%"),
]

# ============================================================================
# 2. 历轮加息 / 降息周期定义（与参考图语义一致：橙底=加息/高利率，蓝底=降息/低利率）
# ============================================================================
RATE_CYCLES: list[dict[str, Any]] = [
    {
        "id": "hike_2000",
        "type": "hike",
        "name": "2000 科网过热高利率尾声",
        "short": "高利率尾声",
        "start": "2000-01-01",
        "end": "2001-01-03",
        "rate_from": 5.50,
        "rate_to": 6.50,
        "reason": "互联网泡沫末期经济过热、通胀抬头，美联储将利率推高至 6.50% 刺破高估值泡沫。",
    },
    {
        "id": "cut_2001",
        "type": "cut",
        "name": "2001–2004 科网泡沫降息周期",
        "short": "降息/低利率",
        "start": "2001-01-03",
        "end": "2004-06-30",
        "rate_from": 6.50,
        "rate_to": 1.00,
        "reason": "互联网泡沫破裂叠加 9·11 事件冲击，连续 13 次降息至 1.00%（45 年低点）防范通缩并托底经济。",
    },
    {
        "id": "hike_2004",
        "type": "hike",
        "name": "2004–2007 地产过热加息周期",
        "short": "加息/高利率",
        "start": "2004-06-30",
        "end": "2007-09-18",
        "rate_from": 1.00,
        "rate_to": 5.25,
        "reason": "低利率催生房地产与信贷繁荣、油价推升通胀，连续 17 次每次 25bp 加息至 5.25% 并维持高位。",
    },
    {
        "id": "cut_2007",
        "type": "cut",
        "name": "2007–2015 次贷危机零利率+QE",
        "short": "降息/零利率+QE",
        "start": "2007-09-18",
        "end": "2015-12-16",
        "rate_from": 5.25,
        "rate_to": 0.25,
        "reason": "美国次贷危机演变为全球金融海啸，紧急降至 0~0.25% 并实施三轮量化宽松（QE1–QE3），零利率持续 7 年。",
    },
    {
        "id": "hike_2015",
        "type": "hike",
        "name": "2015–2019 正常化加息周期",
        "short": "加息/高利率",
        "start": "2015-12-16",
        "end": "2019-07-31",
        "rate_from": 0.25,
        "rate_to": 2.50,
        "reason": "金融危机后美国就业充分、经济稳健复苏，逐步退出 QE 并 9 次加息至 2.50%（2018.12 达峰）同步缩表。",
    },
    {
        "id": "cut_2019",
        "type": "cut",
        "name": "2019–2022 贸易摩擦+疫情零利率",
        "short": "降息/无限QE",
        "start": "2019-07-31",
        "end": "2022-03-16",
        "rate_from": 2.50,
        "rate_to": 0.25,
        "reason": "2019.07–10 因贸易摩擦与全球制造业放缓预防式三连降；2020.03 新冠疫情突发，紧急降至零利率并启动无限 QE。",
    },
    {
        "id": "hike_2022",
        "type": "hike",
        "name": "2022–2024 抗通胀激进加息周期",
        "short": "加息/高利率",
        "start": "2022-03-16",
        "end": "2024-09-18",
        "rate_from": 0.25,
        "rate_to": 5.50,
        "reason": "大放水叠加工业供应链受阻与俄乌冲突引发 40 年最高通胀（CPI 破 9%），11 次暴力加息至 5.50% 并高息维持 14 个月。",
    },
    {
        "id": "cut_2024",
        "type": "cut",
        "name": "2024–2026 预防性降息周期",
        "short": "降息周期",
        "start": "2024-09-18",
        "end": "2026-09-16",
        "rate_from": 5.50,
        "rate_to": 3.75,
        "reason": "美国通胀自高位回落、劳动力市场阶段性降温，2024.09 以 50bp 首降开启宽松，至 2025 年底累计降息 175bp 至 3.50%–3.75%。",
    },
    {
        "id": "hike_2026",
        "type": "hike",
        "name": "2026.09–至今 重启加息周期",
        "short": "重启加息",
        "start": "2026-09-16",
        "end": None,  # 动态填最新日期
        "rate_from": 3.75,
        "rate_to": None,  # 动态填最新利率
        "reason": "美国经济与生产率保持强劲但通胀顽固高于 2% 目标，美联储（沃什任内）于 2026.09 与 2026.12 全票连续两次加息各 25bp 至 4.00%–4.25%。",
    },
]

# ============================================================================
# 3. 图表关键事件气泡（标注在蓝色利率虚线关键转折点上）
# ============================================================================
KEY_EVENTS: list[dict[str, Any]] = [
    {"date": "2001-01-03", "rate": 6.00, "title": "2001.1 科网泡沫紧急降息", "pos": "top", "dy": -26},
    {"date": "2004-06-30", "rate": 1.25, "title": "2004.6 开启17连加息至5.25%", "pos": "bottom", "dy": 22},
    {"date": "2007-09-18", "rate": 4.75, "title": "2007.9 次贷危机爆发开启降息", "pos": "top", "dy": -24},
    {"date": "2008-12-16", "rate": 0.25, "title": "2008.12 降至零利率+QE1", "pos": "top", "dy": -22},
    {"date": "2015-12-16", "rate": 0.50, "title": "2015.12 退出QE首次加息", "pos": "top", "dy": -26},
    {"date": "2018-12-19", "rate": 2.50, "title": "2018.12 加息至2.5%(本轮顶点)", "pos": "top", "dy": -26},
    {"date": "2019-07-31", "rate": 2.25, "title": "2019.7-10 预防式三连降", "pos": "bottom", "dy": 24},
    {"date": "2020-03-15", "rate": 0.25, "title": "2020.3 疫情降至零利率+无限QE", "pos": "top", "dy": -22},
    {"date": "2022-03-16", "rate": 0.50, "title": "2022.3 启动40年最快加息", "pos": "bottom", "dy": 22},
    {"date": "2023-07-26", "rate": 5.50, "title": "2023.7 加息至5.5%(22年新高)", "pos": "top", "dy": -26},
    {"date": "2024-09-18", "rate": 5.00, "title": "2024.9 首降50bp开启降息", "pos": "top", "dy": -26},
    {"date": "2026-09-16", "rate": 4.00, "title": "2026.9 重启加息至4.0%", "pos": "bottom", "dy": 24},
    {"date": "2026-12-09", "rate": 4.25, "title": "2026.12 二次加息至4.25%", "pos": "top", "dy": -24},
]

# ============================================================================
# 4. 全球主要指数配置（Yahoo v8 + 东财 push2his 双源互备）
# ============================================================================
INDICES_META: list[dict[str, Any]] = [
    {"key": "sp500",   "name": "标普500",   "group": "美股",   "yf": "^GSPC",     "em": "100.SPX",    "color": "#1e293b", "darkColor": "#e2e8f0", "inTable": True},
    {"key": "nasdaq",  "name": "纳斯达克",  "group": "美股",   "yf": "^IXIC",     "em": "100.NDX",    "color": "#7c3aed", "darkColor": "#a78bfa", "inTable": True},
    {"key": "dow",     "name": "道琼斯",    "group": "美股",   "yf": "^DJI",      "em": "100.DJIA",   "color": "#0284c7", "darkColor": "#38bdf8", "inTable": False},
    {"key": "sse",     "name": "上证指数",  "group": "A股",    "yf": "000001.SS", "em": "1.000001",   "color": "#dc2626", "darkColor": "#f87171", "inTable": True},
    {"key": "csi300",  "name": "沪深300",   "group": "A股",    "yf": None,        "em": "1.000300",   "color": "#ea580c", "darkColor": "#fb923c", "inTable": True},
    {"key": "chinext", "name": "创业板指",  "group": "A股",    "yf": None,        "em": "0.399006",   "color": "#db2777", "darkColor": "#f472b6", "inTable": False},
    {"key": "hsi",     "name": "恒生指数",  "group": "港股",   "yf": "^HSI",      "em": "100.HSI",    "color": "#0d9488", "darkColor": "#2dd4bf", "inTable": True},
    {"key": "nikkei",  "name": "日经225",   "group": "亚太",   "yf": "^N225",     "em": "100.N225",   "color": "#2563eb", "darkColor": "#60a5fa", "inTable": True},
    {"key": "gold",    "name": "现货黄金",  "group": "大宗",   "yf": "GC=F",      "em": None,         "color": "#d97706", "darkColor": "#fbbf24", "inTable": True},
    {"key": "btc",     "name": "比特币",    "group": "加密",   "yf": "BTC-USD",   "em": None,         "color": "#b45309", "darkColor": "#f59e0b", "inTable": False},
]


def load_json(path: str, default: Any) -> Any:
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json_atomic(path: str, payload: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def fetch_fred_latest_steps(session: requests.Session) -> list[tuple[str, float, str]]:
    """尝试从 FRED 官方 CSV 拉取 DFEDTARU（2008-12 至今），提取比基准表更新的利率变动。"""
    base_max = FOMC_BASE_STEPS[-1][0]
    url = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DFEDTARU"
    try:
        r = session.get(url, headers=HEADERS, timeout=8)
        r.raise_for_status()
        lines = r.text.strip().splitlines()
        if len(lines) < 10 or not lines[0].startswith("observation_date"):
            return []
        added: list[tuple[str, float, str]] = []
        last_rate = FOMC_BASE_STEPS[-1][1]
        for ln in lines[1:]:
            parts = ln.split(",")
            if len(parts) != 2 or parts[1] in ("", "."):
                continue
            dt, val_s = parts[0].strip(), parts[1].strip()
            if dt <= base_max:
                continue
            try:
                val = round(float(val_s), 2)
            except ValueError:
                continue
            if abs(val - last_rate) >= 0.01:
                diff_bp = int(round((val - last_rate) * 100))
                sign = "+" if diff_bp > 0 else ""
                added.append((dt, val, f"{sign}{diff_bp}bp (FRED 自动同步)"))
                last_rate = val
        return added
    except Exception as e:
        print(f"   [FRED] DFEDTARU 直连超时/不可达，沿用内置精准 FOMC 基准表 ({str(e)[:60]})")
        return []


def fetch_yf_weekly(session: requests.Session, sym: str) -> list[list[Any]]:
    """从 Yahoo Finance v8 拉取 2000-01-01 至今周线收盘价 [[YYYY-MM-DD, close], ...]。"""
    p1 = 946684800  # 2000-01-01
    p2 = int(time.time()) + 86400
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1={p1}&period2={p2}&interval=1wk"
    r = session.get(url, headers=HEADERS, timeout=15)
    r.raise_for_status()
    res = ((r.json() or {}).get("chart") or {}).get("result") or []
    if not res:
        return []
    ts_list = res[0].get("timestamp") or []
    closes = (((res[0].get("indicators") or {}).get("quote") or [{}])[0]).get("close") or []
    out: list[list[Any]] = []
    seen = set()
    for ts, c in zip(ts_list, closes):
        if c is None:
            continue
        dt = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
        if dt in seen:
            continue
        seen.add(dt)
        out.append([dt, round(float(c), 2)])
    return out


def fetch_em_weekly(session: requests.Session, secid: str) -> list[list[Any]]:
    """从东方财富 push2his 拉取 2000-01-01 至今周线收盘价 [[YYYY-MM-DD, close], ...]。"""
    url = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    params = {
        "secid": secid,
        "fields1": "f1,f2,f3",
        "fields2": "f51,f53",
        "klt": "102",
        "fqt": "0",
        "beg": "20000101",
        "end": "20500101",
        "lmt": "2500",
    }
    r = session.get(url, params=params, headers=HEADERS, timeout=15)
    r.raise_for_status()
    klines = ((r.json() or {}).get("data") or {}).get("klines") or []
    out: list[list[Any]] = []
    for row in klines:
        parts = row.split(",")
        if len(parts) < 2:
            continue
        try:
            out.append([parts[0], round(float(parts[1]), 2)])
        except ValueError:
            continue
    return out


def fetch_one_index(meta: dict[str, Any], old_series: list[list[Any]]) -> tuple[str, list[list[Any]], str]:
    """按优先级拉取单个指数周线，失败回退备用源或旧缓存。"""
    key = meta["key"]
    s = requests.Session()
    try:
        # 沪深300 / 创业板优先走东财；其他优先走 Yahoo（覆盖 2000 至今更全），失败切东财
        sources: list[tuple[str, str]] = []
        if meta.get("em") and not meta.get("yf"):
            sources.append(("em", meta["em"]))
        else:
            if meta.get("yf"):
                sources.append(("yf", meta["yf"]))
            if meta.get("em"):
                sources.append(("em", meta["em"]))

        for kind, code in sources:
            try:
                pts = fetch_yf_weekly(s, code) if kind == "yf" else fetch_em_weekly(s, code)
                if len(pts) >= 50:
                    return key, pts, f"{kind}:{code}"
            except Exception:
                continue
        return key, old_series, "cache"
    finally:
        s.close()


def collect_data() -> dict[str, Any]:
    cache = load_json(DATA_FILE, {}) or {}
    old_indices = cache.get("indices") or {}

    s = requests.Session()
    try:
        extra_steps = fetch_fred_latest_steps(s)
    finally:
        s.close()

    fed_steps = list(FOMC_BASE_STEPS) + extra_steps
    # 末尾补一条截至今天的延伸点，确保阶梯线一直延伸到图表最右端
    today_str = datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")

    indices: dict[str, list[list[Any]]] = {}
    sources_used: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {
            pool.submit(fetch_one_index, m, old_indices.get(m["key"]) or []): m
            for m in INDICES_META
        }
        for fut in as_completed(futs):
            m = futs[fut]
            key, pts, src = fut.result()
            indices[key] = pts
            sources_used[key] = src
            d0 = pts[0][0] if pts else "-"
            d1 = pts[-1][0] if pts else "-"
            print(f"   [{m['name']:4s}] {len(pts):4d} 周 ({d0} ~ {d1}) [{src}]")

    # 确定所有指数中最新交易日期
    latest_dates = [pts[-1][0] for pts in indices.values() if pts]
    latest_date = max(latest_dates) if latest_dates else today_str
    end_date = max(latest_date, today_str)

    # 动态补全最后一个进行中周期的 end 与 rate_to
    cycles = [dict(c) for c in RATE_CYCLES]
    latest_rate = fed_steps[-1][1]
    if cycles and cycles[-1]["end"] is None:
        cycles[-1]["end"] = end_date
        cycles[-1]["rate_to"] = latest_rate

    payload = {
        "updated_at": datetime.now(BEIJING_TZ).strftime("%Y-%m-%d %H:%M"),
        "end_date": end_date,
        "fed_steps": [[d, r, note] for d, r, note in fed_steps],
        "fed_source": "FOMC 历次议息决议 + FRED DFEDTARU" if extra_steps else "FOMC 历次议息决议基准表",
        "cycles": cycles,
        "events": KEY_EVENTS,
        "indices_meta": INDICES_META,
        "indices": indices,
        "sources_used": sources_used,
    }
    save_json_atomic(DATA_FILE, payload)
    return payload


def build_html(payload: dict[str, Any]) -> str:
    data_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    updated_at = payload["updated_at"]
    latest_rate = payload["fed_steps"][-1][1]
    latest_step_date = payload["fed_steps"][-1][0]
    latest_step_note = payload["fed_steps"][-1][2]
    low_rate = max(0.0, round(latest_rate - 0.25, 2))
    rate_range_text = f"{low_rate:.2f}% – {latest_rate:.2f}%"

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>美联储利率周期与全球主要指数走势</title>
<script>
(function () {{
  var t = 'light';
  try {{
    var qs = new URLSearchParams(window.location.search);
    if (qs.get('theme') === 'dark') t = 'dark';
    else if (qs.get('theme') === 'light') t = 'light';
    else if (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) t = 'dark';
  }} catch (e) {{}}
  document.documentElement.setAttribute('data-theme', t);
}})();
</script>
<script src="https://cdn.jsdelivr.net/npm/echarts@5.5.0/dist/echarts.min.js"></script>
<style>
:root {{
  --bg: #eef1f5;
  --card: #ffffff;
  --card-soft: #f7f9fb;
  --border: #e2e7ee;
  --text: #141b24;
  --sub: #5c6775;
  --muted: #65707e;
  --accent: #1a6dd4;
  --up: #d93a2b;
  --up-bg: rgba(217, 58, 43, 0.10);
  --down: #0f8a5f;
  --down-bg: rgba(15, 138, 95, 0.10);
  --hike-tag: #c2410c;
  --hike-tag-bg: rgba(234, 88, 12, 0.12);
  --cut-tag: #0369a1;
  --cut-tag-bg: rgba(2, 132, 199, 0.12);
  --chip: #f2f5f9;
  --chip-on: #e7eefb;
  --grid: #eef2f7;
  --radius: 10px;
  --shadow: 0 1px 2px rgba(16, 24, 40, 0.05);
}}
[data-theme="dark"] {{
  color-scheme: dark;
  --bg: #14161a;
  --card: #1b1e24;
  --card-soft: #20242c;
  --border: #2c313a;
  --text: #d7dae0;
  --sub: #9aa3b2;
  --muted: #8b93a1;
  --accent: #69a8ff;
  --up: #ff6f5f;
  --up-bg: rgba(255, 111, 95, 0.14);
  --down: #3ecf8e;
  --down-bg: rgba(62, 207, 142, 0.14);
  --hike-tag: #fb923c;
  --hike-tag-bg: rgba(251, 146, 60, 0.16);
  --cut-tag: #38bdf8;
  --cut-tag-bg: rgba(56, 189, 248, 0.16);
  --chip: #1e242c;
  --chip-on: #22303f;
  --grid: #232932;
  --shadow: 0 1px 2px rgba(0, 0, 0, 0.35);
}}
* {{ box-sizing: border-box; }}
html, body {{
  margin: 0; padding: 0;
  background: var(--bg); color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  font-size: 13px; line-height: 1.55;
  -webkit-font-smoothing: antialiased;
  font-variant-numeric: tabular-nums;
}}
.page {{
  max-width: 1400px; margin: 0 auto;
  padding: 18px 20px 36px;
  display: flex; flex-direction: column; gap: 14px;
}}
.hd {{
  display: flex; align-items: flex-start; justify-content: space-between; flex-wrap: wrap;
  gap: 14px; padding: 2px 2px 0;
}}
.hd h1 {{
  margin: 0; font-size: 22px; font-weight: 800; letter-spacing: -0.4px;
  display: flex; align-items: center; gap: 9px;
}}
.hd h1 .dot {{
  width: 8px; height: 8px; border-radius: 50%; background: var(--accent); flex: none;
  box-shadow: 0 0 0 3px rgba(26, 109, 212, 0.14);
}}
.hd .sub {{ margin: 5px 0 0; font-size: 12.5px; color: var(--muted); }}
.hd-side {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
.badge {{
  display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px; border-radius: 999px;
  background: var(--chip); border: 1px solid var(--border); font-size: 11.5px; color: var(--muted);
  white-space: nowrap;
}}
.badge i {{ width: 6px; height: 6px; border-radius: 50%; background: var(--accent); flex: none; }}

.kpi-grid {{
  display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 1px;
  background: var(--border); border: 1px solid var(--border); border-radius: var(--radius);
  box-shadow: var(--shadow); overflow: hidden;
}}
.kpi-card {{ background: var(--card); padding: 12px 14px; display: flex; flex-direction: column; gap: 2px; }}
.kpi-label {{ font-size: 11.5px; color: var(--muted); }}
.kpi-val {{ font-size: 20px; font-weight: 800; letter-spacing: -0.4px; line-height: 1.3; }}
.kpi-val.up {{ color: var(--up); }}
.kpi-val.down {{ color: var(--down); }}
.kpi-val.hike {{ color: var(--hike-tag); }}
.kpi-val.cut {{ color: var(--cut-tag); }}
.kpi-sub {{ font-size: 11px; color: var(--muted); line-height: 1.45; }}

.card {{
  background: var(--card); border: 1px solid var(--border); border-radius: var(--radius);
  box-shadow: var(--shadow); padding: 14px 16px;
  display: flex; flex-direction: column; gap: 10px;
}}
.card-head {{
  display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px;
}}
.card-title {{ font-size: 14.5px; font-weight: 800; display: flex; align-items: center; gap: 8px; }}
.legend-strip {{
  display: flex; align-items: center; gap: 14px; flex-wrap: wrap;
  font-size: 11.5px; color: var(--sub);
}}
.leg-item {{ display: inline-flex; align-items: center; gap: 5px; }}
.leg-swatch {{ width: 12px; height: 12px; border-radius: 3px; display: inline-block; }}
.leg-dash {{ width: 18px; height: 0; border-top: 2px dashed #1a6dd4; display: inline-block; }}
[data-theme="dark"] .leg-dash {{ border-top-color: #60a5fa; }}

.ctrl-row {{
  display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap;
  gap: 8px; padding: 8px 10px; background: var(--card-soft);
  border: 1px solid var(--border); border-radius: 8px;
}}
.ctrl-group {{ display: flex; align-items: center; gap: 5px; flex-wrap: wrap; }}
.ctrl-label {{ font-size: 11.5px; color: var(--muted); font-weight: 700; margin-right: 2px; }}
.pill {{
  border: 1px solid var(--border); background: var(--card); color: var(--sub);
  font: inherit; font-size: 11.5px; font-weight: 600; padding: 4px 10px;
  border-radius: 6px; cursor: pointer; transition: all 0.15s ease;
  display: inline-flex; align-items: center; gap: 5px;
}}
.pill:hover {{ color: var(--text); border-color: var(--accent); }}
.pill.active {{
  background: var(--chip-on); color: var(--accent); border-color: var(--accent);
}}
.pill .sw {{ width: 7px; height: 7px; border-radius: 50%; display: inline-block; }}

.chart-box {{ width: 100%; height: 520px; }}
.chart-tip {{
  font-size: 11.5px; color: var(--muted);
  display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px;
}}

.tbl-wrap {{ overflow-x: auto; }}
table {{
  width: 100%; border-collapse: collapse; font-size: 12px;
}}
th, td {{
  padding: 9px 10px; border-bottom: 1px solid var(--border); text-align: left;
  vertical-align: middle;
}}
th {{
  font-size: 11.5px; font-weight: 700; color: var(--muted); background: var(--card-soft);
  white-space: nowrap;
}}
tbody tr {{ cursor: pointer; transition: background 0.14s ease; }}
tbody tr:hover {{ background: var(--chip); }}
tbody tr.focused {{ background: var(--chip-on); }}
.num {{ text-align: right; white-space: nowrap; font-weight: 600; }}
.pos {{ color: var(--up); }}
.neg {{ color: var(--down); }}
.tag {{
  display: inline-flex; align-items: center; padding: 2px 8px; border-radius: 999px;
  font-size: 11px; font-weight: 700; white-space: nowrap;
}}
.tag.hike {{ background: var(--hike-tag-bg); color: var(--hike-tag); }}
.tag.cut {{ background: var(--cut-tag-bg); color: var(--cut-tag); }}
.reason-cell {{ min-width: 240px; max-width: 380px; color: var(--sub); line-height: 1.5; }}

.foot {{
  font-size: 11.5px; color: var(--muted); padding: 4px 2px;
  display: flex; flex-wrap: wrap; gap: 10px; justify-content: space-between;
}}
.foot a {{ color: var(--accent); text-decoration: none; }}
.foot a:hover {{ text-decoration: underline; }}

@media (max-width: 900px) {{
  .kpi-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
  .chart-box {{ height: 420px; }}
}}
</style>
</head>
<body>
<div class="page">
  <header class="hd">
    <div>
      <h1><span class="dot"></span>美联储利率周期与全球主要指数走势</h1>
      <p class="sub">追踪 2000 年至今美联储历轮加息/降息周期、关键议息转折原因及全球主要股指与大类资产表现</p>
    </div>
    <div class="hd-side">
      <span class="badge"><i></i>当前目标利率：{rate_range_text}</span>
      <span class="badge">更新：{updated_at}</span>
    </div>
  </header>

  <section class="kpi-grid">
    <div class="kpi-card">
      <div class="kpi-label">联邦基金目标利率区间</div>
      <div class="kpi-val">{rate_range_text}</div>
      <div class="kpi-sub">最近调整：{latest_step_date}（{latest_step_note}）</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">当前所处利率周期</div>
      <div class="kpi-val cut" id="kpiCycleName">—</div>
      <div class="kpi-sub" id="kpiCycleDur">—</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">本轮周期累计调息</div>
      <div class="kpi-val" id="kpiRateDelta">—</div>
      <div class="kpi-sub" id="kpiRateRange">—</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label" id="kpiIdxLabel">当前指数本轮周期涨跌</div>
      <div class="kpi-val" id="kpiIdxChg">—</div>
      <div class="kpi-sub" id="kpiIdxSub">—</div>
    </div>
  </section>

  <section class="card">
    <div class="card-head">
      <div class="card-title">
        <span>📈 美联储利率 vs 主要指数双轴走势图</span>
        <button class="pill" id="btnResetFocus" style="display:none;">↺ 恢复区间</button>
      </div>
      <div class="legend-strip">
        <span class="leg-item"><span class="leg-dash"></span>美联储联邦基金利率（右轴）</span>
        <span class="leg-item"><span class="leg-swatch" style="background:rgba(245,158,11,0.34);border:1px solid rgba(217,119,6,0.45);"></span>橙底 = 加息周期 / 高利率</span>
        <span class="leg-item"><span class="leg-swatch" style="background:rgba(14,165,233,0.26);border:1px solid rgba(2,132,199,0.45);"></span>蓝底 = 降息周期 / 低利率</span>
      </div>
    </div>

    <div class="ctrl-row">
      <div class="ctrl-group" id="idxPills">
        <span class="ctrl-label">指数：</span>
      </div>
      <div class="ctrl-group">
        <button class="pill" id="btnCompare" title="将所选区间起点归一为 100，同时对比多条指数">📊 多指数归一对比</button>
        <button class="pill" id="btnLog" title="切换左轴对数坐标，长周期等比例看涨跌">对数坐标</button>
        <button class="pill active" id="btnEvents">事件标注</button>
        <button class="pill active" id="btnBands">周期底色</button>
      </div>
    </div>

    <div class="ctrl-row" style="padding:6px 10px;">
      <div class="ctrl-group" id="rangePills">
        <span class="ctrl-label">时间区间：</span>
        <button class="pill" data-start="2000-01-01">2000 – 至今（全周期）</button>
        <button class="pill" data-start="2007-01-01">2007 – 至今</button>
        <button class="pill active" data-start="2015-01-01">2015 – 至今</button>
        <button class="pill" data-start="2020-01-01">2020 – 至今</button>
      </div>
      <div class="ctrl-group" style="font-size:11.5px;color:var(--muted);">
        <span>提示：滚轮或底部滑块可自由缩放；点击下方表格任意周期行可一键聚焦</span>
      </div>
    </div>

    <div id="mainChart" class="chart-box"></div>
    <div class="chart-tip">
      <span id="chartModeHint">单指数模式：左轴显示真实点位，右轴蓝色虚线显示美联储目标利率上限（%）。</span>
      <span>红涨绿跌口径 · 周频收盘价</span>
    </div>
  </section>

  <section class="card">
    <div class="card-head">
      <div class="card-title">📋 历轮加息 / 降息周期原因与主要指数涨跌幅复盘</div>
      <span style="font-size:11.5px;color:var(--muted);">点击任意周期行，上方主图自动缩放聚焦至该周期</span>
    </div>
    <div class="tbl-wrap">
      <table>
        <thead>
          <tr id="cycleThead"></tr>
        </thead>
        <tbody id="cycleTbody"></tbody>
      </table>
    </div>
  </section>

  <footer class="foot">
    <div>
      数据源：
      <a href="https://www.federalreserve.gov/monetarypolicy/openmarket.htm" target="_blank" rel="noopener">美联储 FOMC 议息决议</a> ·
      <a href="https://fred.stlouisfed.org/series/DFEDTARU" target="_blank" rel="noopener">FRED (DFEDTARU)</a> ·
      <a href="https://finance.yahoo.com/" target="_blank" rel="noopener">Yahoo Finance</a> ·
      <a href="https://quote.eastmoney.com/" target="_blank" rel="noopener">东方财富</a>
    </div>
    <div>注：2008-12 之后利率采用联邦基金目标区间上限；各周期涨跌幅按区间首尾最近周收盘价计算。</div>
  </footer>
</div>

<script>
const RAW = {data_json};

const state = {{
  activeIdx: 'sp500',
  compareMode: false,
  compareKeys: ['sp500', 'nasdaq', 'sse', 'gold'],
  rangeStart: '2015-01-01',
  focusCycle: null,
  logScale: false,
  showEvents: true,
  showBands: true,
}};

let chart = null;

function isDark() {{
  return document.documentElement.getAttribute('data-theme') === 'dark';
}}

function cssVar(name) {{
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}}

function getMeta(key) {{
  return RAW.indices_meta.find(m => m.key === key) || RAW.indices_meta[0];
}}

function toDateStr(val) {{
  if (typeof val === 'number' || /^\\d{{10,13}}$/.test(String(val))) {{
    const d = new Date(Number(val));
    const y = d.getUTCFullYear();
    const m = String(d.getUTCMonth() + 1).padStart(2, '0');
    const day = String(d.getUTCDate()).padStart(2, '0');
    return `${{y}}-${{m}}-${{day}}`;
  }}
  return String(val).slice(0, 10);
}}

function getRateAt(dateStr) {{
  const dt = toDateStr(dateStr);
  let r = RAW.fed_steps[0][1];
  for (let i = 0; i < RAW.fed_steps.length; i++) {{
    if (RAW.fed_steps[i][0] <= dt) r = RAW.fed_steps[i][1];
    else break;
  }}
  return r;
}}

function getCycleAt(dateStr) {{
  const dt = toDateStr(dateStr);
  for (let i = RAW.cycles.length - 1; i >= 0; i--) {{
    const c = RAW.cycles[i];
    if (dt >= c.start && dt <= c.end) return c;
  }}
  return null;
}}

function calcReturn(pts, startDate, endDate) {{
  if (!pts || !pts.length) return null;
  let first = null, last = null;
  for (let i = 0; i < pts.length; i++) {{
    const d = pts[i][0];
    if (d >= startDate && first === null) first = pts[i];
    if (d <= endDate) last = pts[i];
  }}
  // 若区间起点早于指数最早可用日期，则不强行失真计算
  if (!first || !last || first[0] > endDate || !first[1]) return null;
  if (first[0] > startDate) {{
    const diffDays = (new Date(first[0]) - new Date(startDate)) / 86400000;
    if (diffDays > 120) return null;
  }}
  return ((last[1] - first[1]) / first[1]) * 100;
}}

function fmtPct(v) {{
  if (v === null || v === undefined || isNaN(v)) return '<span style="color:var(--muted)">—</span>';
  const cls = v >= 0 ? 'pos' : 'neg';
  const sign = v >= 0 ? '+' : '';
  return `<span class="${{cls}}">${{sign}}${{v.toFixed(1)}}%</span>`;
}}

function updateKPIs() {{
  const cur = RAW.cycles[RAW.cycles.length - 1];
  const months = Math.max(1, Math.round((new Date(cur.end) - new Date(cur.start)) / (86400000 * 30.44)));
  const elName = document.getElementById('kpiCycleName');
  elName.textContent = cur.type === 'hike' ? '加息 / 高利率周期' : '降息周期';
  elName.className = 'kpi-val ' + (cur.type === 'hike' ? 'hike' : 'cut');
  document.getElementById('kpiCycleDur').textContent = `${{cur.start}} 至今（已持续约 ${{months}} 个月）`;

  const deltaBp = Math.round((cur.rate_to - cur.rate_from) * 100);
  const elDelta = document.getElementById('kpiRateDelta');
  elDelta.textContent = `${{deltaBp >= 0 ? '+' : ''}}${{deltaBp}} bp`;
  elDelta.className = 'kpi-val ' + (deltaBp >= 0 ? 'hike' : 'cut');
  document.getElementById('kpiRateRange').textContent = `上限从 ${{cur.rate_from.toFixed(2)}}% → ${{cur.rate_to.toFixed(2)}}%`;

  const m = getMeta(state.activeIdx);
  const ret = calcReturn(RAW.indices[state.activeIdx], cur.start, cur.end);
  document.getElementById('kpiIdxLabel').textContent = `${{m.name}}本轮周期涨跌`;
  const elChg = document.getElementById('kpiIdxChg');
  if (ret === null) {{
    elChg.textContent = '—';
    elChg.className = 'kpi-val';
  }} else {{
    elChg.textContent = `${{ret >= 0 ? '+' : ''}}${{ret.toFixed(2)}}%`;
    elChg.className = 'kpi-val ' + (ret >= 0 ? 'up' : 'down');
  }}
  const pts = RAW.indices[state.activeIdx] || [];
  const lastPt = pts.length ? pts[pts.length - 1] : null;
  document.getElementById('kpiIdxSub').textContent = lastPt
    ? `最新周收：${{lastPt[1].toLocaleString('en-US', {{maximumFractionDigits:2}})}}（${{lastPt[0]}}）`
    : '暂无数据';
}}

function renderIndexPills() {{
  const box = document.getElementById('idxPills');
  box.innerHTML = '<span class="ctrl-label">指数：</span>';
  const dark = isDark();
  RAW.indices_meta.forEach(m => {{
    const btn = document.createElement('button');
    const active = state.compareMode
      ? state.compareKeys.includes(m.key)
      : state.activeIdx === m.key;
    btn.className = 'pill' + (active ? ' active' : '');
    const col = dark ? m.darkColor : m.color;
    btn.innerHTML = `<span class="sw" style="background:${{col}}"></span>${{m.name}}`;
    btn.onclick = () => {{
      if (state.compareMode) {{
        const i = state.compareKeys.indexOf(m.key);
        if (i >= 0) {{
          if (state.compareKeys.length > 1) state.compareKeys.splice(i, 1);
        }} else {{
          if (state.compareKeys.length >= 5) state.compareKeys.shift();
          state.compareKeys.push(m.key);
        }}
        state.activeIdx = state.compareKeys[0];
      }} else {{
        state.activeIdx = m.key;
      }}
      renderIndexPills();
      updateKPIs();
      renderChart();
    }};
    box.appendChild(btn);
  }});
}}

function renderCycleTable() {{
  const tblIndices = RAW.indices_meta.filter(m => m.inTable);
  const thead = document.getElementById('cycleThead');
  thead.innerHTML =
    '<th>周期类型</th><th>起止时间</th><th>利率变化</th><th>核心触发原因与宏观背景</th>' +
    tblIndices.map(m => `<th class="num">${{m.name}}</th>`).join('');

  const tbody = document.getElementById('cycleTbody');
  tbody.innerHTML = '';
  const list = [...RAW.cycles].reverse();
  list.forEach(c => {{
    const tr = document.createElement('tr');
    if (state.focusCycle && state.focusCycle.id === c.id) tr.className = 'focused';
    const isHike = c.type === 'hike';
    const bp = Math.round((c.rate_to - c.rate_from) * 100);
    const cells = tblIndices.map(m => {{
      const ret = calcReturn(RAW.indices[m.key], c.start, c.end);
      return `<td class="num">${{fmtPct(ret)}}</td>`;
    }}).join('');
    tr.innerHTML = `
      <td><span class="tag ${{isHike ? 'hike' : 'cut'}}">${{isHike ? '▲ 加息/高息' : '▼ 降息/低息'}}</span></td>
      <td style="white-space:nowrap;font-weight:600;">${{c.start.slice(0,7)}} ~ ${{c.end === RAW.end_date ? '至今' : c.end.slice(0,7)}}</td>
      <td style="white-space:nowrap;">${{c.rate_from.toFixed(2)}}% → <b>${{c.rate_to.toFixed(2)}}%</b><div style="font-size:10.5px;color:var(--muted)">${{bp>=0?'+':''}}${{bp}}bp</div></td>
      <td class="reason-cell">${{c.reason}}</td>
      ${{cells}}
    `;
    tr.onclick = () => {{
      if (state.focusCycle && state.focusCycle.id === c.id) {{
        state.focusCycle = null;
      }} else {{
        state.focusCycle = c;
      }}
      document.getElementById('btnResetFocus').style.display = state.focusCycle ? 'inline-flex' : 'none';
      renderCycleTable();
      renderChart();
      document.getElementById('mainChart').scrollIntoView({{ behavior: 'smooth', block: 'center' }});
    }};
    tbody.appendChild(tr);
  }});
}}

function buildFedSeries(minDate, maxDate) {{
  const pts = [];
  let startVal = RAW.fed_steps[0][1];
  for (let i = 0; i < RAW.fed_steps.length; i++) {{
    if (RAW.fed_steps[i][0] <= minDate) startVal = RAW.fed_steps[i][1];
    else break;
  }}
  pts.push([minDate, startVal]);
  for (let i = 0; i < RAW.fed_steps.length; i++) {{
    const d = RAW.fed_steps[i][0];
    if (d > minDate && d <= maxDate) {{
      pts.push([d, RAW.fed_steps[i][1]]);
    }}
  }}
  const lastRate = pts.length ? pts[pts.length - 1][1] : startVal;
  if (!pts.length || pts[pts.length - 1][0] < maxDate) {{
    pts.push([maxDate, lastRate]);
  }}
  return pts;
}}

function renderChart() {{
  if (!chart) chart = echarts.init(document.getElementById('mainChart'));
  const dark = isDark();
  const textCol = cssVar('--text') || (dark ? '#d7dae0' : '#141b24');
  const subCol = cssVar('--muted') || (dark ? '#8b93a1' : '#65707e');
  const gridCol = cssVar('--grid') || (dark ? '#232932' : '#eef2f7');
  const cardCol = cssVar('--card') || (dark ? '#1b1e24' : '#ffffff');
  const borderCol = cssVar('--border') || (dark ? '#2c313a' : '#e2e7ee');
  const fedLineCol = dark ? '#60a5fa' : '#1a6dd4';

  let minDate = state.rangeStart;
  let maxDate = RAW.end_date;
  if (state.focusCycle) {{
    // 聚焦周期时前后各留约 3 个月缓冲视野
    const sDt = new Date(state.focusCycle.start);
    sDt.setMonth(sDt.getMonth() - 3);
    const eDt = new Date(state.focusCycle.end);
    eDt.setMonth(eDt.getMonth() + 3);
    const padStart = sDt.toISOString().slice(0, 10);
    const padEnd = eDt.toISOString().slice(0, 10);
    minDate = padStart < '2000-01-01' ? '2000-01-01' : padStart;
    maxDate = padEnd > RAW.end_date ? RAW.end_date : padEnd;
  }}

  const fedData = buildFedSeries(minDate, maxDate);

  // 背景周期色带（橙底=加息/高利率，蓝底=降息/低利率）
  const hikeBg = dark ? 'rgba(245, 158, 11, 0.14)' : 'rgba(245, 158, 11, 0.18)';
  const cutBg  = dark ? 'rgba(14, 165, 233, 0.14)' : 'rgba(56, 189, 248, 0.17)';
  const hikeLbl = dark ? '#fbbf24' : '#b45309';
  const cutLbl  = dark ? '#38bdf8' : '#0369a1';

  const markAreas = [];
  if (state.showBands) {{
    RAW.cycles.forEach(c => {{
      if (c.end < minDate || c.start > maxDate) return;
      const a0 = c.start < minDate ? minDate : c.start;
      const a1 = c.end > maxDate ? maxDate : c.end;
      const isHike = c.type === 'hike';
      const isFocused = state.focusCycle && state.focusCycle.id === c.id;
      markAreas.push([
        {{
          xAxis: a0,
          name: c.short,
          itemStyle: {{
            color: isHike ? hikeBg : cutBg,
            borderColor: isFocused ? (isHike ? '#f59e0b' : '#0ea5e9') : 'transparent',
            borderWidth: isFocused ? 1.5 : 0,
          }},
          label: {{
            show: true,
            position: 'insideTop',
            distance: 6,
            color: isHike ? hikeLbl : cutLbl,
            fontSize: 11,
            fontWeight: 700,
          }}
        }},
        {{ xAxis: a1 }}
      ]);
    }});
  }}

  // 关键事件气泡（附着在蓝色利率线上）
  const markPoints = [];
  if (state.showEvents) {{
    const visibleEv = RAW.events.filter(ev => ev.date >= minDate && ev.date <= maxDate);
    visibleEv.forEach((ev, idx) => {{
      const offsetY = ev.dy || (idx % 2 === 0 ? -24 : 22);
      markPoints.push({{
        coord: [ev.date, ev.rate],
        symbol: 'circle',
        symbolSize: 7,
        itemStyle: {{
          color: fedLineCol,
          borderColor: cardCol,
          borderWidth: 1.5,
        }},
        label: {{
          show: true,
          formatter: ev.title,
          position: offsetY < 0 ? 'top' : 'bottom',
          distance: 8,
          backgroundColor: dark ? 'rgba(20, 34, 52, 0.92)' : 'rgba(239, 246, 255, 0.94)',
          borderColor: dark ? 'rgba(96, 165, 250, 0.55)' : 'rgba(26, 109, 212, 0.45)',
          borderWidth: 1,
          borderRadius: 4,
          padding: [3, 6],
          color: dark ? '#bfdbfe' : '#1e40af',
          fontSize: 10.5,
          fontWeight: 600,
          lineHeight: 14,
        }}
      }});
    }});
  }}

  const series = [];
  const selectedKeys = state.compareMode ? state.compareKeys : [state.activeIdx];

  selectedKeys.forEach(k => {{
    const m = getMeta(k);
    const rawPts = (RAW.indices[k] || []).filter(p => p[0] >= minDate && p[0] <= maxDate);
    let dataPts = rawPts;
    if (state.compareMode && rawPts.length) {{
      const base = rawPts[0][1] || 1;
      dataPts = rawPts.map(p => [p[0], Number(((p[1] / base) * 100).toFixed(2))]);
    }}
    series.push({{
      name: m.name,
      type: 'line',
      yAxisIndex: 0,
      showSymbol: false,
      smooth: false,
      data: dataPts,
      lineStyle: {{
        width: state.compareMode ? 1.8 : 2.1,
        color: dark ? m.darkColor : m.color,
      }},
      itemStyle: {{ color: dark ? m.darkColor : m.color }},
      z: 3,
    }});
  }});

  // 美联储利率阶梯虚线（右轴）
  series.push({{
    name: '美联储联邦基金利率',
    type: 'line',
    yAxisIndex: 1,
    step: 'end',
    showSymbol: false,
    data: fedData,
    lineStyle: {{
      width: 2,
      type: 'dashed',
      color: fedLineCol,
    }},
    itemStyle: {{ color: fedLineCol }},
    markArea: {{ silent: true, data: markAreas }},
    markPoint: {{ silent: true, data: markPoints }},
    z: 4,
  }});

  const hintEl = document.getElementById('chartModeHint');
  if (state.compareMode) {{
    hintEl.textContent = '多指数归一对比模式：所选区间起点均归一为 100，可点击上方指数标签增减对比标的（最多 5 个）。';
  }} else {{
    const m = getMeta(state.activeIdx);
    hintEl.textContent = `单指数模式：左轴显示 ${{m.name}} 真实点位，右轴蓝色虚线显示美联储目标利率上限（%）。`;
  }}

  const option = {{
    animationDuration: 350,
    backgroundColor: 'transparent',
    grid: {{ left: 62, right: 56, top: 44, bottom: 64 }},
    tooltip: {{
      trigger: 'axis',
      backgroundColor: dark ? 'rgba(24, 28, 36, 0.96)' : 'rgba(255, 255, 255, 0.97)',
      borderColor: borderCol,
      borderWidth: 1,
      textStyle: {{ color: textCol, fontSize: 12 }},
      axisPointer: {{
        type: 'line',
        lineStyle: {{ color: subCol, type: 'dashed', width: 1 }},
      }},
      formatter: function (params) {{
        if (!params || !params.length) return '';
        const dt = toDateStr(params[0].axisValue);
        const ym = `${{dt.slice(0, 4)}}年${{dt.slice(5, 7)}}月`;
        const rate = getRateAt(dt);
        const cyc = getCycleAt(dt);
        let html = `<div style="font-weight:800;margin-bottom:4px;">${{ym}} <span style="font-weight:500;font-size:11px;color:${{subCol}}">(${{dt}})</span></div>`;
        if (cyc) {{
          const tagCol = cyc.type === 'hike' ? (dark ? '#fb923c' : '#c2410c') : (dark ? '#38bdf8' : '#0369a1');
          html += `<div style="font-size:11px;color:${{tagCol}};font-weight:700;margin-bottom:4px;">${{cyc.name}}</div>`;
        }}
        params.forEach(p => {{
          if (p.seriesName === '美联储联邦基金利率') return;
          const v = Array.isArray(p.value) ? p.value[1] : p.value;
          const suffix = state.compareMode ? ' (基期=100)' : '';
          html += `<div style="display:flex;justify-content:space-between;gap:14px;">` +
            `<span>${{p.marker}}${{p.seriesName}}</span>` +
            `<b>${{Number(v).toLocaleString('en-US', {{maximumFractionDigits:2}})}}${{suffix}}</b></div>`;
        }});
        html += `<div style="display:flex;justify-content:space-between;gap:14px;margin-top:3px;padding-top:3px;border-top:1px dashed ${{borderCol}};">` +
          `<span><span style="display:inline-block;width:10px;border-top:2px dashed ${{fedLineCol}};vertical-align:middle;margin-right:5px;"></span>美联储利率上限</span>` +
          `<b style="color:${{fedLineCol}}">${{rate.toFixed(2)}}%</b></div>`;
        if (cyc) {{
          html += `<div style="max-width:290px;white-space:normal;font-size:11px;color:${{subCol}};margin-top:5px;line-height:1.45;">原因：${{cyc.reason}}</div>`;
        }}
        return html;
      }}
    }},
    xAxis: {{
      type: 'time',
      min: minDate,
      max: maxDate,
      axisLine: {{ lineStyle: {{ color: borderCol }} }},
      axisLabel: {{ color: subCol, fontSize: 11 }},
      splitLine: {{ show: false }},
    }},
    yAxis: [
      {{
        type: state.logScale ? 'log' : 'value',
        name: state.compareMode ? '归一指数 (起点=100)' : getMeta(state.activeIdx).name,
        nameTextStyle: {{ color: subCol, fontSize: 11, padding: [0, 0, 0, 12] }},
        scale: true,
        axisLabel: {{ color: subCol, fontSize: 11 }},
        splitLine: {{ lineStyle: {{ color: gridCol }} }},
      }},
      {{
        type: 'value',
        name: '利率 (%)',
        nameTextStyle: {{ color: fedLineCol, fontSize: 11, padding: [0, 12, 0, 0] }},
        min: 0,
        max: function (v) {{ return Math.max(6, Math.ceil(v.max + 1)); }},
        axisLabel: {{
          color: fedLineCol,
          fontSize: 11,
          formatter: function (v) {{ return v.toFixed(1) + '%'; }},
        }},
        splitLine: {{ show: false }},
      }},
    ],
    dataZoom: [
      {{ type: 'inside', xAxisIndex: 0, filterMode: 'none' }},
      {{
        type: 'slider',
        xAxisIndex: 0,
        height: 22,
        bottom: 10,
        borderColor: borderCol,
        fillerColor: dark ? 'rgba(105,168,255,0.18)' : 'rgba(26,109,212,0.14)',
        textStyle: {{ color: subCol, fontSize: 10 }},
      }},
    ],
    series: series,
  }};

  chart.setOption(option, true);
}}

// 事件绑定
document.getElementById('btnCompare').onclick = function () {{
  state.compareMode = !state.compareMode;
  this.classList.toggle('active', state.compareMode);
  renderIndexPills();
  renderChart();
}};
document.getElementById('btnLog').onclick = function () {{
  state.logScale = !state.logScale;
  this.classList.toggle('active', state.logScale);
  renderChart();
}};
document.getElementById('btnEvents').onclick = function () {{
  state.showEvents = !state.showEvents;
  this.classList.toggle('active', state.showEvents);
  renderChart();
}};
document.getElementById('btnBands').onclick = function () {{
  state.showBands = !state.showBands;
  this.classList.toggle('active', state.showBands);
  renderChart();
}};
document.getElementById('btnResetFocus').onclick = function () {{
  state.focusCycle = null;
  this.style.display = 'none';
  renderCycleTable();
  renderChart();
}};
document.querySelectorAll('#rangePills .pill').forEach(btn => {{
  btn.onclick = function () {{
    state.focusCycle = null;
    document.getElementById('btnResetFocus').style.display = 'none';
    state.rangeStart = this.getAttribute('data-start');
    document.querySelectorAll('#rangePills .pill').forEach(b => b.classList.toggle('active', b === this));
    renderCycleTable();
    renderChart();
  }};
}});

window.addEventListener('resize', () => {{ if (chart) chart.resize(); }});
window.addEventListener('message', ev => {{
  if (ev && ev.data && ev.data.type === 'cftc-theme') {{
    document.documentElement.setAttribute('data-theme', ev.data.theme === 'dark' ? 'dark' : 'light');
    renderIndexPills();
    renderChart();
  }}
}});

renderIndexPills();
updateKPIs();
renderCycleTable();
renderChart();
</script>
</body>
</html>
"""


def generate_fed_rate_dashboard() -> str:
    print("=" * 60)
    print("  美联储利率周期与全球主要指数走势看板生成")
    print("=" * 60)
    payload = collect_data()
    html = build_html(payload)
    os.makedirs(os.path.dirname(OUTPUT_HTML), exist_ok=True)
    with open(OUTPUT_HTML, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"✅ 看板已生成：{OUTPUT_HTML}（{len(html):,} 字符）")
    return OUTPUT_HTML


def main() -> int:
    generate_fed_rate_dashboard()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
