#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全球存储周期与头部原厂深度看板生成器。

数据来源：
  1. 实时行情、总市值、PE(TTM)、PB：
     - 美股 & A 股（MU / SNDK / WDC / STX / 兆易 / 澜起 / 江波龙 / 佰维）：东方财富 ulist.np 批量接口
     - 韩股 & 日股（三星电子 / SK 海力士 / 铠侠）：Yahoo Finance Chart + yfinance 基本面兜底
     - 汇率折算（KRW / JPY / CNY → USD）：open.er-api.com 实时汇率
  2. 头部公司 5 年月度历史市值曲线（统一十亿美元 $B）：Yahoo Finance v8 Chart 月线
  3. DRAM / NAND 合约价指数、现货-合约剪刀差、CapEx/营收、DIO 库存周转天数、HBM 晶圆占比及扩产里程碑：
     data/storage_cycle_history.json

输出：
  - data/storage_cycle.json（实时+历史快照缓存）
  - web/storage_dashboard.html（独立交互面板，嵌入主看板第六页「其他 → 存储」）

用法：
    python storage_dashboard.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import requests

BEIJING_TZ = timezone(timedelta(hours=8))
HISTORY_FILE = os.path.join("data", "storage_cycle_history.json")
CACHE_FILE = os.path.join("data", "storage_cycle.json")
OUTPUT_HTML = os.path.join("web", "storage_dashboard.html")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
}

# 全球头部存储原厂 + A 股核心产业链代表
COMPANIES = [
    # key, name, ticker, group, currency, em_secid, yahoo_sym, fallback_shares, business, track_mcap_history
    ("samsung", "三星电子", "005930.KS", "global", "KRW", "",           "005930.KS", 5_969_782_550, "DRAM #1 · NAND #1 · HBM",      True),
    ("skhynix", "SK海力士", "000660.KS", "global", "KRW", "",           "000660.KS",   728_002_365, "HBM #1 · DRAM #2 · NAND",      True),
    ("mu",      "美光科技", "MU",        "global", "USD", "105.MU",     "MU",        1_110_000_000, "DRAM #3 · HBM3E · NAND",       True),
    ("sndk",    "闪迪",     "SNDK",      "global", "USD", "105.SNDK",   "SNDK",        145_000_000, "NAND 闪存原厂（西数拆分）",     True),
    ("kioxia",  "铠侠",     "285A.T",    "global", "JPY", "",           "285A.T",      539_000_000, "NAND 全球前三（原东芝存储）",   True),
    ("wdc",     "西部数据", "WDC",       "global", "USD", "105.WDC",    "WDC",         345_000_000, "企业级 HDD · 存储系统",         True),
    ("stx",     "希捷科技", "STX",       "global", "USD", "105.STX",    "STX",         212_000_000, "AI 数据中心近线 HDD",           False),
    ("gd",      "兆易创新", "603986.SS", "cn",     "CNY", "1.603986",   "603986.SS",   664_000_000, "NOR Flash #2 · 利基 DRAM",     True),
    ("montage", "澜起科技", "688008.SS", "cn",     "CNY", "1.688008",   "688008.SS", 1_144_000_000, "DDR5 内存接口芯片全球龙头",     False),
    ("longsys", "江波龙",   "301308.SZ", "cn",     "CNY", "0.301308",   "301308.SZ",   416_000_000, "存储模组龙头 · 企业级 SSD",     False),
    ("biwin",   "佰维存储", "688525.SS", "cn",     "CNY", "1.688525",   "688525.SS",   431_000_000, "存储封测一体化 · AI 端侧存储",  False),
]

_TLS = threading.local()
_SESSIONS_LOCK = threading.Lock()
_SESSIONS: list[requests.Session] = []


def _get_session() -> requests.Session:
    s = getattr(_TLS, "session", None)
    if s is None:
        s = requests.Session()
        _TLS.session = s
        with _SESSIONS_LOCK:
            _SESSIONS.append(s)
    return s


def _close_sessions() -> None:
    with _SESSIONS_LOCK:
        items = list(_SESSIONS)
        _SESSIONS.clear()
    for s in items:
        try:
            s.close()
        except Exception:
            pass
    if hasattr(_TLS, "session"):
        delattr(_TLS, "session")


def _to_float(v: Any, allow_zero: bool = False) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f:  # NaN
        return None
    return f if (allow_zero or f != 0) else None


def fetch_fx_rates() -> dict[str, float]:
    """获取 1 USD 对应各币种汇率，失败回退常见参考值。"""
    rates = {"USD": 1.0, "KRW": 1380.0, "JPY": 152.0, "CNY": 7.10}
    try:
        r = _get_session().get("https://open.er-api.com/v6/latest/USD", headers=HEADERS, timeout=8)
        r.raise_for_status()
        d = (r.json() or {}).get("rates") or {}
        for k in ("KRW", "JPY", "CNY"):
            val = _to_float(d.get(k))
            if val and val > 0:
                rates[k] = round(val, 4)
    except Exception as e:
        print(f"  [warn] 汇率拉取失败，使用参考汇率: {e}")
    return rates


def fetch_em_quotes() -> dict[str, dict]:
    """批量拉取东财美股 & A 股实时股价、涨跌幅、总市值、PE(TTM)、PB。"""
    secids = [c[5] for c in COMPANIES if c[5]]
    if not secids:
        return {}
    url = "https://push2.eastmoney.com/api/qt/ulist.np/get"
    params = {
        "fltt": 2,
        "invt": 2,
        "fields": "f12,f14,f2,f3,f9,f20,f23,f115",
        "secids": ",".join(secids),
        "ut": "fa5fd1943c7b386f172d6893dbfba10b",
    }
    out: dict[str, dict] = {}
    try:
        r = _get_session().get(
            url, params=params, headers={**HEADERS, "Referer": "https://quote.eastmoney.com/"}, timeout=10
        )
        r.raise_for_status()
        rows = ((r.json() or {}).get("data") or {}).get("diff") or []
        by_code = {str(row.get("f12") or "").strip(): row for row in rows}
        for c in COMPANIES:
            key, _, ticker, _, _, em_secid, _, _, _, _ = c
            if not em_secid:
                continue
            code = em_secid.split(".", 1)[-1]
            row = by_code.get(code)
            if not row:
                continue
            pe_ttm = _to_float(row.get("f115"), allow_zero=True)
            if pe_ttm is None:
                pe_ttm = _to_float(row.get("f9"), allow_zero=True)
            out[key] = {
                "price": _to_float(row.get("f2")),
                "change_pct": _to_float(row.get("f3"), allow_zero=True),
                "mcap_local": _to_float(row.get("f20")),
                "pe_ttm": round(pe_ttm, 2) if pe_ttm is not None else None,
                "pb": round(_to_float(row.get("f23")), 2) if _to_float(row.get("f23")) is not None else None,
            }
    except Exception as e:
        print(f"  [warn] 东财批量行情失败: {e}")
    return out


def fetch_yahoo_monthly(sym: str) -> dict:
    """拉取 Yahoo Finance 2016 年至今月度收盘价序列 + 最新价格。"""
    # 2016-01-01 00:00:00 UTC = 1451606400
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/"
        f"{urllib.parse.quote(sym)}?period1=1451606400&period2=2000000000&interval=1mo"
    )
    r = _get_session().get(url, headers=HEADERS, timeout=10)
    r.raise_for_status()
    res = ((r.json() or {}).get("chart") or {}).get("result") or []
    if not res:
        return {}
    node = res[0]
    meta = node.get("meta") or {}
    gmtoffset = int(meta.get("gmtoffset") or 0)
    timestamps = node.get("timestamp") or []
    closes = ((node.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    monthly: dict[str, float] = {}
    for ts, c in zip(timestamps, closes):
        cv = _to_float(c)
        if ts is None or cv is None or cv <= 0:
            continue
        ym = datetime.fromtimestamp(int(ts) + gmtoffset, timezone.utc).strftime("%Y-%m")
        monthly[ym] = round(cv, 4)
    latest_px = _to_float(meta.get("regularMarketPrice"))
    prev_close = _to_float(meta.get("chartPreviousClose") or meta.get("previousClose"))
    pts = sorted(monthly.items())
    if latest_px is None and pts:
        latest_px = pts[-1][1]
    yoy_pct = None
    if len(pts) >= 13 and pts[-13][1] > 0 and latest_px:
        yoy_pct = round((latest_px / pts[-13][1] - 1.0) * 100.0, 2)
    return {
        "price": latest_px,
        "prev_close": prev_close,
        "yoy_pct": yoy_pct,
        "monthly": pts,
    }


def _parse_num_str(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    m = re.search(r"-?\d+(?:,\d+)*(?:\.\d+)?", str(raw))
    if not m:
        return None
    return _to_float(m.group(0).replace(",", ""))


def fetch_yf_fundamentals(sym: str) -> dict:
    """补充韩股/日股的 PE(TTM)、PB（Naver Finance / StockAnalysis 优先，yfinance 兜底）。"""
    out: dict[str, Any] = {}
    sess = _get_session()
    if sym.endswith(".KS"):
        code = sym.split(".", 1)[0]
        try:
            url = f"https://m.stock.naver.com/api/stock/{code}/integration"
            r = sess.get(url, headers=HEADERS, timeout=8)
            r.raise_for_status()
            infos = {it.get("code"): it.get("value") for it in ((r.json() or {}).get("totalInfos") or [])}
            pe = _parse_num_str(infos.get("per"))
            pb = _parse_num_str(infos.get("pbr"))
            if pe is not None:
                out["pe_ttm"] = round(pe, 2)
            if pb is not None:
                out["pb"] = round(pb, 2)
        except Exception:
            pass
    elif sym.endswith(".T"):
        code = sym.split(".", 1)[0]
        try:
            r = sess.get(f"https://stockanalysis.com/quote/tyo/{code}/", headers=HEADERS, timeout=8)
            if r.ok:
                m_pe = re.search(r"PE Ratio.*?<td[^>]*>([0-9.,]+)", r.text, re.S)
                if m_pe:
                    pe = _parse_num_str(m_pe.group(1))
                    if pe is not None:
                        out["pe_ttm"] = round(pe, 2)
            r2 = sess.get(f"https://stockanalysis.com/quote/tyo/{code}/statistics/", headers=HEADERS, timeout=8)
            if r2.ok:
                m_pb = re.search(r"Price\s*/\s*Book.*?<td[^>]*>([0-9.,]+)", r2.text, re.S)
                if m_pb:
                    pb = _parse_num_str(m_pb.group(1))
                    if pb is not None:
                        out["pb"] = round(pb, 2)
        except Exception:
            pass

    if out.get("pe_ttm") is not None and out.get("pb") is not None:
        return out

    try:
        import yfinance as yf  # type: ignore

        info = yf.Ticker(sym).info or {}
        if out.get("mcap_local") is None and _to_float(info.get("marketCap")):
            out["mcap_local"] = _to_float(info.get("marketCap"))
        if out.get("pe_ttm") is None and _to_float(info.get("trailingPE")):
            out["pe_ttm"] = round(float(info["trailingPE"]), 2)
        if out.get("pb") is None and _to_float(info.get("priceToBook")):
            out["pb"] = round(float(info["priceToBook"]), 2)
    except Exception:
        pass
    return out


def load_json(path: str, default: Any) -> Any:
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json_atomic(path: str, payload: Any) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def collect_market_snapshot() -> dict:
    """并行拉取全部存储公司实时估值与 5 年月度历史市值曲线，并合并缓存兜底。"""
    prev = load_json(CACHE_FILE, {})
    prev_companies = {c.get("key"): c for c in (prev.get("companies") or []) if isinstance(c, dict)}
    prev_hist = prev.get("mcap_history") or {}

    try:
        fx = fetch_fx_rates()
        em_map = fetch_em_quotes()

        yahoo_map: dict[str, dict] = {}
        yf_fund_map: dict[str, dict] = {}

        ex = ThreadPoolExecutor(max_workers=8)
        try:
            futs_y = {ex.submit(fetch_yahoo_monthly, c[6]): c[0] for c in COMPANIES}
            futs_f = {
                ex.submit(fetch_yf_fundamentals, c[6]): c[0]
                for c in COMPANIES
                if not c[5]  # 无东财直连的韩/日股补充 PE/PB/市值
            }
            for fut in as_completed(list(futs_y) + list(futs_f), timeout=35):
                if fut in futs_y:
                    k = futs_y[fut]
                    try:
                        yahoo_map[k] = fut.result(timeout=1) or {}
                    except Exception:
                        pass
                else:
                    k = futs_f[fut]
                    try:
                        yf_fund_map[k] = fut.result(timeout=1) or {}
                    except Exception:
                        pass
        except Exception:
            pass
        finally:
            ex.shutdown(wait=False, cancel_futures=True)
    finally:
        _close_sessions()

    companies_out = []
    all_months: set[str] = set()
    raw_hist_series: dict[str, dict[str, float]] = {}

    for spec in COMPANIES:
        key, name, ticker, group, currency, em_secid, yahoo_sym, fallback_shares, business, track_hist = spec
        em = em_map.get(key) or {}
        yh = yahoo_map.get(key) or {}
        yf_f = yf_fund_map.get(key) or {}
        old = prev_companies.get(key) or {}

        price = em.get("price") or yh.get("price") or old.get("price")
        change_pct = em.get("change_pct")
        if change_pct is None:
            change_pct = yf_f.get("change_pct")
        if change_pct is None:
            change_pct = old.get("change_pct")

        mcap_local = em.get("mcap_local") or yf_f.get("mcap_local")
        if not mcap_local and price and fallback_shares:
            mcap_local = price * fallback_shares
        fx_rate = fx.get(currency, 1.0)
        mcap_usd_b = round(mcap_local / fx_rate / 1e9, 2) if (mcap_local and fx_rate) else old.get("mcap_usd_b")

        pe_ttm = em.get("pe_ttm") if em.get("pe_ttm") is not None else (
            yf_f.get("pe_ttm") if yf_f.get("pe_ttm") is not None else old.get("pe_ttm")
        )
        pb = em.get("pb") if em.get("pb") is not None else (
            yf_f.get("pb") if yf_f.get("pb") is not None else old.get("pb")
        )
        yoy_pct = yh.get("yoy_pct") if yh.get("yoy_pct") is not None else old.get("yoy_pct")

        companies_out.append({
            "key": key,
            "name": name,
            "ticker": ticker,
            "group": group,
            "currency": currency,
            "price": round(price, 2) if price is not None else None,
            "change_pct": round(change_pct, 2) if change_pct is not None else None,
            "mcap_usd_b": mcap_usd_b,
            "pe_ttm": pe_ttm,
            "pb": pb,
            "yoy_pct": yoy_pct,
            "business": business,
        })

        if track_hist:
            monthly = yh.get("monthly") or []
            if monthly and price and mcap_usd_b:
                scale = mcap_usd_b / price
                s_map = {}
                for ym, px in monthly:
                    s_map[ym] = round(px * scale, 2)
                    all_months.add(ym)
                raw_hist_series[key] = s_map
            elif isinstance(prev_hist.get("series"), dict) and key in prev_hist["series"]:
                old_months = prev_hist.get("months") or []
                old_vals = prev_hist["series"].get(key) or []
                s_map = {}
                for ym, val in zip(old_months, old_vals):
                    if val is not None:
                        s_map[ym] = val
                        all_months.add(ym)
                raw_hist_series[key] = s_map

    months_sorted = sorted(all_months)
    hist_series = {}
    for key, s_map in raw_hist_series.items():
        hist_series[key] = [s_map.get(ym) for ym in months_sorted]

    now_str = datetime.now(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")
    snapshot = {
        "updated_at": now_str,
        "fx_rates": fx,
        "companies": companies_out,
        "mcap_history": {
            "months": months_sorted,
            "series": hist_series,
        },
    }
    save_json_atomic(CACHE_FILE, snapshot)
    return snapshot


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<title>全球存储周期与头部原厂深度面板</title>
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
  --warn: #b45309;
  --warn-bg: rgba(180, 83, 9, 0.10);
  --chip: #f2f5f9;
  --chip-on: #e7eefb;
  --grid: #eef2f7;
  --radius: 10px;
  --shadow: 0 1px 2px rgba(16, 24, 40, 0.05);
}
[data-theme="dark"] {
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
  --warn: #f5a524;
  --warn-bg: rgba(245, 165, 36, 0.14);
  --chip: #1e242c;
  --chip-on: #22303f;
  --grid: #232932;
  --shadow: 0 1px 2px rgba(0, 0, 0, 0.35);
}
* { box-sizing: border-box; }
html, body {
  margin: 0; padding: 0;
  background: var(--bg); color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  font-size: 13px; line-height: 1.55;
  -webkit-font-smoothing: antialiased;
  font-variant-numeric: tabular-nums;
}
.page {
  max-width: 1400px; margin: 0 auto;
  padding: 18px 20px 36px;
  display: flex; flex-direction: column; gap: 14px;
}
/* ---------- 页头（同 ETF 份额看板 .hd） ---------- */
.hd {
  display: flex; align-items: flex-start; justify-content: space-between; flex-wrap: wrap;
  gap: 16px; padding: 2px 2px 0;
}
.hd h1 {
  margin: 0; font-size: 22px; font-weight: 800; letter-spacing: -0.4px;
  display: flex; align-items: center; gap: 9px;
}
.hd h1 .dot {
  width: 8px; height: 8px; border-radius: 50%; background: var(--accent); flex: none;
  box-shadow: 0 0 0 3px rgba(26, 109, 212, 0.14);
}
.hd .sub { margin: 5px 0 0; font-size: 12.5px; color: var(--muted); }
.hd-side { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.badge {
  display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px; border-radius: 999px;
  background: var(--chip); border: 1px solid var(--border); font-size: 11.5px; color: var(--muted);
  white-space: nowrap;
}
.badge i { width: 6px; height: 6px; border-radius: 50%; background: var(--accent); flex: none; }

/* ---------- 页签（同 ETF 份额看板 .viewtabs） ---------- */
.top-bar {
  display: flex; align-items: flex-end; justify-content: space-between; flex-wrap: wrap; gap: 10px;
  border-bottom: 1px solid var(--border);
  padding: 0 2px;
}
.sub-tabs { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; }
.sub-tab {
  position: relative; top: 1px;
  border: 1px solid transparent; border-bottom: none;
  background: transparent; color: var(--muted);
  padding: 8px 16px; border-radius: 9px 9px 0 0;
  font-family: inherit; font-size: 13px; font-weight: 700; cursor: pointer;
  display: inline-flex; align-items: center; gap: 6px; white-space: nowrap;
  transition: color 0.16s ease, background 0.16s ease;
}
.sub-tab:hover { color: var(--text); }
.sub-tab.active {
  background: var(--card); border-color: var(--border); color: var(--text);
}
.sub-tab.active::after {
  content: ''; position: absolute; left: 12px; right: 12px; bottom: -1px;
  height: 2px; background: var(--accent); border-radius: 2px;
}
.reset-btn {
  border: 1px solid var(--border); background: var(--card); color: var(--text);
  font: inherit; font-size: 11.5px; padding: 5px 11px; border-radius: 7px; cursor: pointer;
  display: none; align-items: center; gap: 5px;
  transition: background 0.15s ease, border-color 0.15s ease;
}
.reset-btn.show { display: inline-flex; }
.reset-btn:hover { background: var(--chip-on); border-color: var(--accent); }

.panel { display: none; flex-direction: column; gap: 14px; }
.panel.active { display: flex; }

.kpi-grid {
  display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 1px;
  background: var(--border); border: 1px solid var(--border); border-radius: var(--radius);
  box-shadow: var(--shadow); overflow: hidden;
}
.kpi-card { background: var(--card); padding: 12px 14px; display: flex; flex-direction: column; gap: 2px; }
.kpi-label { font-size: 11.5px; color: var(--muted); }
.kpi-val { font-size: 20px; font-weight: 800; letter-spacing: -0.4px; line-height: 1.3; }
.kpi-val.up { color: var(--up); }
.kpi-val.down { color: var(--down); }
.kpi-val.warn { color: var(--warn); }
.kpi-sub { font-size: 10.5px; color: var(--muted); line-height: 1.5; }

.card {
  background: var(--card); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 14px 16px; box-shadow: var(--shadow);
}
.card-head {
  display: flex; align-items: flex-start; justify-content: space-between; flex-wrap: wrap;
  gap: 12px; margin-bottom: 8px;
}
.card-head > div { min-width: 0; }
.card-title {
  margin: 0; font-size: 13.5px; font-weight: 700; letter-spacing: -0.1px;
  display: flex; align-items: center; gap: 6px;
}
.card-sub { font-size: 11px; color: var(--muted); margin-top: 3px; line-height: 1.6; }

.callout {
  background: var(--card); border: 1px solid var(--border); border-left: 3px solid var(--warn);
  border-radius: var(--radius); padding: 12px 16px; font-size: 11.5px; color: var(--sub);
  line-height: 1.85; box-shadow: var(--shadow);
}
.callout b { color: var(--warn); }

.chart-box { width: 100%; height: 430px; }
.chart-box-sm { width: 100%; height: 330px; }
.two-col { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }

.toggle-group {
  display: inline-flex; gap: 2px; flex-wrap: wrap;
  background: var(--chip); border-radius: 7px; padding: 2px;
}
.toggle-btn {
  border: 0; background: transparent; color: var(--muted); font: inherit;
  font-size: 11.5px; padding: 4px 10px; border-radius: 5px; cursor: pointer;
  white-space: nowrap; line-height: 1.5;
  transition: background 0.15s ease, color 0.15s ease;
}
.toggle-btn:hover { color: var(--text); }
.toggle-btn.active {
  background: var(--card); color: var(--text); font-weight: 600;
  box-shadow: 0 1px 2px rgba(16, 24, 40, 0.10);
}

.phases-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
.phase-card {
  background: var(--card); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 11px 12px; box-shadow: var(--shadow); cursor: pointer;
  transition: transform 0.14s ease, border-color 0.14s ease;
  display: flex; flex-direction: column; justify-content: space-between; gap: 6px;
}
.phase-card:hover { transform: translateY(-2px); border-color: var(--accent); }
.phase-card.active { border-color: var(--accent); box-shadow: 0 0 0 2px rgba(26, 115, 232, 0.22); }
.phase-badge {
  display: inline-block; font-size: 11px; font-weight: 700; padding: 2px 8px; border-radius: 999px;
  background: var(--card-soft); color: var(--sub);
}
.phase-card.tone-up .phase-badge { background: var(--up-bg); color: var(--up); }
.phase-card.tone-down .phase-badge { background: var(--down-bg); color: var(--down); }
.phase-name { font-size: 13.5px; font-weight: 700; margin-top: 3px; }
.phase-list { margin: 2px 0 0; padding-left: 16px; font-size: 11.5px; color: var(--sub); }
.phase-foot { font-size: 11px; color: var(--muted); border-top: 1px dashed var(--border); padding-top: 6px; }

.tbl-wrap { overflow-x: auto; }
table.mkt-table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
table.mkt-table th, table.mkt-table td {
  padding: 9px 10px; text-align: right; border-bottom: 1px solid var(--border); white-space: nowrap;
}
table.mkt-table th:first-child, table.mkt-table td:first-child,
table.mkt-table th:nth-child(2), table.mkt-table td:nth-child(2),
table.mkt-table th:last-child, table.mkt-table td:last-child { text-align: left; }
table.mkt-table th {
  background: var(--card-soft); color: var(--muted); font-weight: 600; font-size: 11.5px;
  position: sticky; top: 0;
}
table.mkt-table tbody tr:last-child td { border-bottom: none; }
table.mkt-table tbody tr:hover td { background: var(--card-soft); }
.pill { display: inline-block; padding: 1px 7px; border-radius: 999px; font-size: 11px; font-weight: 600; }
.pill-up { background: var(--up-bg); color: var(--up); }
.pill-down { background: var(--down-bg); color: var(--down); }
.pill-warn { background: var(--warn-bg); color: var(--warn); }

.insight-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
.insight-card {
  background: var(--card); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 12px 13px; box-shadow: var(--shadow);
}
.insight-card h4 { margin: 0 0 6px; font-size: 13.5px; }
.insight-card p { margin: 0; font-size: 12px; color: var(--sub); line-height: 1.6; }

.sources-card {
  background: var(--card); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 12px 16px; font-size: 11.5px; color: var(--sub); line-height: 1.8;
  box-shadow: var(--shadow);
}
.sources-card b { color: var(--text); }
.sources-card a { color: var(--accent); text-decoration: none; }
.sources-card a:hover { text-decoration: underline; }

.video-embed-wrap {
  display: flex; flex-direction: column; align-items: center; gap: 10px;
  padding: 6px 0 2px;
}
.video-embed-stage {
  width: 100%; max-width: 560px; min-height: 120px;
  display: flex; align-items: center; justify-content: center;
  border: 1px dashed var(--border); border-radius: 10px;
  background: var(--card-soft); padding: 14px;
}
.video-embed-stage.loaded {
  border: none; background: transparent; padding: 0; min-height: auto;
}
.video-btn {
  border: 1px solid var(--accent); background: var(--accent); color: #fff;
  padding: 6px 14px; border-radius: 8px; font-size: 12.5px; font-weight: 600;
  cursor: pointer; text-decoration: none; display: inline-flex; align-items: center; gap: 5px;
}
.video-btn.ghost {
  background: var(--card-soft); color: var(--text); border-color: var(--border);
}
.video-btn.ghost:hover { border-color: var(--accent); color: var(--accent); }

.footnote { font-size: 10.5px; color: var(--muted); text-align: right; line-height: 1.6; }

@media (max-width: 1280px) {
  .phases-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 1024px) {
  .kpi-grid, .phases-grid, .insight-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .two-col { grid-template-columns: 1fr; }
}
@media (max-width: 640px) {
  .page { padding: 12px 12px 24px; gap: 12px; }
  .hd h1 { font-size: 19px; }
  .sub-tab { padding: 7px 11px; font-size: 12px; }
  /* KPI 带保持两列，与房价面板一致（四行单列过散） */
  .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .phases-grid, .insight-grid { grid-template-columns: 1fr; }
  .card { padding: 12px 13px; }
  .chart-box { height: 360px; }
  .chart-box-sm { height: 280px; }
}
</style>
</head>
<body>
<div class="page">
  <header class="hd">
    <div>
      <h1><span class="dot"></span>存储周期面板</h1>
      <p class="sub">DRAM / NAND 合约价周期、原厂 CapEx 强度与估值定位 · 数据源见文末</p>
    </div>
    <div class="hd-side">
      <span class="badge"><i></i><span id="updatedNote"></span></span>
      <button class="reset-btn" id="resetPhaseBtn" type="button">🔄 还原全区间</button>
    </div>
  </header>

  <div class="top-bar">
    <div class="sub-tabs" id="subTabs">
      <button class="sub-tab active" data-tab="cycle" type="button">📉 价格周期 vs 扩产滞后</button>
      <button class="sub-tab" data-tab="makers" type="button">🏢 头部原厂市值与 PE 陷阱</button>
      <button class="sub-tab" data-tab="mcap" type="button">📈 头部公司历史市值趋势</button>
    </div>
  </div>

  <!-- 子页 1：价格周期 vs 扩产滞后 -->
  <section class="panel active" id="panel-cycle">
    <div class="kpi-grid" id="cycleKpis"></div>
    <div class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title" id="cycleChartTitle">📉 DRAM / NAND 合约价周期 vs 行业 CapEx 强度与扩产/减产里程碑（2016–2026）</h2>
          <div class="card-sub" id="cycleChartSub">核心规律：高盈利触发大举扩产（CapEx/营收 &gt; 35%）→ 经过 18~24 个月建厂与爬坡后新产能集中投放 → 供给过剩价格回落；低谷联合减产 + 砍 CapEx 逼出周期底部。</div>
        </div>
        <div class="toggle-group" id="priceModeGroup">
          <button class="toggle-btn active" data-mode="index" type="button">合约价指数 (2016=100)</button>
          <button class="toggle-btn" data-mode="unit" type="button">实际单价：1TB SSD ($) / 1GB DDR ($)</button>
        </div>
      </div>
      <div id="chartCycle" class="chart-box"></div>
    </div>
    <div class="phases-grid" id="phasesGrid"></div>

    <div class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">🎬 存储周期深度解读</h2>
        </div>
        <a class="video-btn ghost" href="https://x.com/CryptoSociety42/status/2127640405051388259" target="_blank" rel="noopener">在 X 原帖打开 ↗</a>
      </div>
      <div class="video-embed-wrap">
        <div class="video-embed-stage" id="xVideoStage">
          <span style="color:var(--sub);font-size:12.5px">⏳ 正在加载视频...</span>
        </div>
      </div>
    </div>
  </section>

  <!-- 子页 2：头部原厂市值与 PE 陷阱 -->
  <section class="panel" id="panel-makers">
    <div class="callout">
      <b>💡 存储股最经典的「PE 周期陷阱」—— 看起来最便宜的时候，往往正是存储最贵的时候：</b><br>
      存储是典型的强周期重资产行业，切忌用成长股的思维看 PE。当 AI 算力与 HBM 景气度冲向高潮、市场一致高喊“永远缺存储”时，原厂盈利爆发会把 <b>PE 压到极低（如 4.7x~12x）</b>，表面看着极其便宜，实则往往对应 <b>周期利润顶峰 + 高 PB（市净率）+ 新一轮巨额 CapEx 扩产启动</b>——一旦后续 AI 资本开支增速边际放缓，或 18~24 个月后新晶圆产能集中释放，便容易触发“盈利下修 + 杀估值”的双重风险；相反，在行业最绝望的<b>周期底部</b>，原厂大幅亏损导致 PE 极高甚至为负、表面最“贵”，但此时 <b>PB 跌至 1.0x~1.5x</b> 且大厂被迫联合减产、大砍 CapEx，反而往往才是胜率最高的逆向击球区。
    </div>
    <div class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title" id="valHistTitle">📊 2016–2026 三大存储原厂历史 PB (市净率) 走势</h2>
          <div class="card-sub" id="valHistSub">对照可见：每轮周期底部三大原厂 PB 均回落至 1.0x~1.4x 区间，而在景气高潮期 PB 大幅抬升、PE 反而被压至极低。</div>
        </div>
        <div class="toggle-group" id="valHistModeGroup">
          <button class="toggle-btn active" data-mode="pb" type="button">PB (市净率) 历史走势</button>
          <button class="toggle-btn" data-mode="pe" type="button">PE (TTM) 历史走势</button>
        </div>
      </div>
      <div id="chartValHist" class="chart-box-sm"></div>
    </div>
    <div class="two-col">
      <div class="card">
        <div class="card-head">
          <div>
            <h2 class="card-title">🎯 估值周期定位：PE(TTM) vs PB(市净率) 气泡图</h2>
            <div class="card-sub">气泡面积代表总市值（亿美元），关注「低 PE + 高 PB」景气高位特征</div>
          </div>
        </div>
        <div id="chartPePb" class="chart-box-sm"></div>
      </div>
      <div class="card">
        <div class="card-head">
          <div>
            <h2 class="card-title">💰 全球头部存储公司总市值对比（亿美元 $B）</h2>
            <div class="card-sub">按最新实时汇率统一折算为美元口径</div>
          </div>
        </div>
        <div id="chartMcapBar" class="chart-box-sm"></div>
      </div>
    </div>
    <div class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">🌍 全球核心存储原厂 &amp; 🇨🇳 A 股产业链核心标的实时对照</h2>
          <div class="card-sub" id="fxNote"></div>
        </div>
      </div>
      <div class="tbl-wrap">
        <table class="mkt-table">
          <thead>
            <tr>
              <th>公司</th>
              <th>代码 / 阵营</th>
              <th>最新价</th>
              <th>近1年涨跌</th>
              <th>总市值 ($B)</th>
              <th>PE (TTM)</th>
              <th>PB (市净率)</th>
              <th>核心业务定位</th>
            </tr>
          </thead>
          <tbody id="makersTableBody"></tbody>
        </table>
      </div>
    </div>
  </section>

  <!-- 子页 3：头部公司历史市值趋势 -->
  <section class="panel" id="panel-mcap">
    <div class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">📈 前几大存储公司 2016 年以来市值变化趋势（统一美元口径）</h2>
          <div class="card-sub">覆盖 2016 至今完整三轮存储周期；点击下方图例可单独隐藏/高亮任意公司，对比可见市值通常领先存储器合约价 1~2 个季度见底与启动。</div>
        </div>
        <div class="toggle-group" id="mcapModeGroup">
          <button class="toggle-btn active" data-mode="abs" type="button">绝对市值（十亿美元 $B）</button>
          <button class="toggle-btn" data-mode="norm" type="button">相对涨幅（起点=100）</button>
        </div>
      </div>
      <div id="chartMcapTrend" class="chart-box"></div>
    </div>
  </section>

  <div class="sources-card">
    <div><b>📎 数据源说明与参考链接：</b></div>
    <div>• <b>实时市值 / PE(TTM) / PB 与 5 年历史市值曲线</b>：美股与 A 股取自 <a href="https://quote.eastmoney.com/" target="_blank" rel="noopener">东方财富行情中心 ↗</a>；韩股 PE/PB 取自 <a href="https://m.stock.naver.com/" target="_blank" rel="noopener">Naver Finance ↗</a>；日股 PE/PB 取自 <a href="https://stockanalysis.com/quote/tyo/285A/" target="_blank" rel="noopener">StockAnalysis ↗</a>；5 年月度历史收盘价取自 <a href="https://finance.yahoo.com/" target="_blank" rel="noopener">Yahoo Finance ↗</a>；汇率折算取自 <a href="https://open.er-api.com/" target="_blank" rel="noopener">ExchangeRate-API ↗</a>。</div>
    <div>• <b>存储器价格周期（合约价指数 / 1TB SSD / 1GB DDR）</b>：DRAM/NAND 合约价与现货剪刀差参考 <a href="https://www.dramexchange.com/" target="_blank" rel="noopener">TrendForce / DRAMeXchange ↗</a> 公开季度口径；1TB NVMe SSD 均价参考 <a href="https://pcpartpicker.com/trends/price/internal-hard-drive/" target="_blank" rel="noopener">PCPartPicker 零售价格趋势 ↗</a>（含长期 3D NAND 工艺通缩）；1GB DDR 均价按主流颗粒折算（2016–2023Q3 为 DDR4 8Gb，2023Q4 起切换为 DDR5 16Gb 折算每 GB）。</div>
    <div>• <b>CapEx 强度 / 库存天数 (DIO) / 扩产里程碑</b>：汇总自 <a href="https://investors.micron.com/" target="_blank" rel="noopener">Micron IR ↗</a>、<a href="https://www.skhynix.com/eng/ir/" target="_blank" rel="noopener">SK hynix IR ↗</a>、<a href="https://www.samsung.com/global/ir/" target="_blank" rel="noopener">Samsung IR ↗</a> 季度财报与公开行业研报。</div>
  </div>
  <div class="footnote" id="footnote"></div>
</div>

<script>
(function () {
  var SNAP = __SNAP_JSON__;
  var HIST = __HIST_JSON__;
  var activeTab = 'cycle';
  var activePhaseIdx = null;
  var priceMode = 'index';
  var valHistMode = 'pb';
  var mcapMode = 'abs';

  var charts = {};
  function getChart(id) {
    if (!charts[id]) {
      var el = document.getElementById(id);
      if (el) charts[id] = echarts.init(el);
    }
    return charts[id];
  }

  function isDark() { return document.documentElement.getAttribute('data-theme') === 'dark'; }
  function tc() {
    var d = isDark();
    return {
      text: d ? '#d7dae0' : '#141b24',
      sub: d ? '#9aa3b2' : '#5c6775',
      grid: d ? '#232932' : '#eef2f7',
      axis: d ? '#3b4354' : '#d9e0e9',
      up: d ? '#ff6f5f' : '#d93a2b',
      down: d ? '#3ecf8e' : '#0f8a5f',
      blue: d ? '#69a8ff' : '#1a6dd4',
      purple: d ? '#c084fc' : '#7c3aed',
      amber: d ? '#f5a524' : '#b45309',
      cyan: d ? '#22d3ee' : '#0891b2',
      pink: d ? '#f472b6' : '#db2777',
      tipBg: d ? '#20242c' : '#ffffff',
      tipBorder: d ? '#2c313a' : '#e2e7ee',
      evBg: d ? 'rgba(30,34,42,0.92)' : 'rgba(255,255,255,0.95)',
      areaHi: d ? 'rgba(105,168,255,0.14)' : 'rgba(26,109,212,0.10)'
    };
  }
  function esc(s) { return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
  function fmt(v, d) { return (v == null || isNaN(v)) ? '--' : Number(v).toFixed(d == null ? 2 : d); }

  function renderCycleTab() {
    var c = tc();
    var q = HIST.quarters;
    var dram = HIST.dram_contract;
    var nand = HIST.nand_contract;
    var ssd1tb = HIST.ssd_1tb_usd || [];
    var ddr1gb = HIST.ddr_1gb_usd || [];
    var capex = HIST.capex_to_rev;
    var dio = HIST.dio_days;
    var hbm = HIST.hbm_wafer_share;
    var last = q.length - 1;

    document.getElementById('cycleKpis').innerHTML = [
      { l: '最新 1TB SSD / 1GB DDR 均价', v: '$' + (ssd1tb[last] || '--') + ' / $' + fmt(ddr1gb[last], 1), s: '1TB SSD 较 2023 低谷($42) +' + (ssd1tb[last] ? ((ssd1tb[last]/42 - 1)*100).toFixed(0) : '--') + '% · DDR5 口径', cls: 'up' },
      { l: '最新行业 CapEx / 营收', v: capex[last] + '%', s: capex[last] >= 35 ? '⚠️ 突破 35% 警戒线，关注 18~24 月新产能' : '处于合理扩张区间', cls: capex[last] >= 35 ? 'warn' : '' },
      { l: '最新行业库存天数 (DIO)', v: dio[last] + ' 天', s: '正常 90~110 天（2023Q1 峰值 162 天）', cls: dio[last] < 90 ? 'up' : '' },
      { l: 'HBM 晶圆产能占比', v: hbm[last] + '%', s: '1x HBM ≈ 3x DDR5 晶圆，结构性挤占供给', cls: '' }
    ].map(function (k) {
      return '<div class="kpi-card"><div class="kpi-label">' + k.l + '</div><div class="kpi-val ' + k.cls + '">' + k.v + '</div><div class="kpi-sub">' + k.s + '</div></div>';
    }).join('');

    // 阶段卡片
    var pHost = document.getElementById('phasesGrid');
    pHost.innerHTML = (HIST.phases || []).map(function (p, idx) {
      var act = activePhaseIdx === idx ? ' active' : '';
      var pts = (p.points || []).map(function (t) { return '<li>' + esc(t) + '</li>'; }).join('');
      return '<div class="phase-card tone-' + (p.tone || 'up') + act + '" data-pidx="' + idx + '">' +
        '<div><span class="phase-badge">' + esc(p.range[0]) + ' – ' + esc(p.range[1]) + '</span>' +
        '<div class="phase-name">' + esc(p.name) + '</div>' +
        '<ul class="phase-list">' + pts + '</ul></div>' +
        '<div class="phase-foot">' + esc(p.summary) + '</div></div>';
    }).join('');
    pHost.querySelectorAll('.phase-card').forEach(function (el) {
      el.addEventListener('click', function () {
        var idx = parseInt(this.getAttribute('data-pidx'), 10);
        activePhaseIdx = (activePhaseIdx === idx) ? null : idx;
        renderCycleTab();
      });
    });
    document.getElementById('resetPhaseBtn').classList.toggle('show', activePhaseIdx !== null);

    var markPoints = [];
    var markLines = [];
    (HIST.events || []).forEach(function (ev, i) {
      var qi = q.indexOf(ev.quarter);
      if (qi < 0) return;
      var col = ev.type === 'expand' ? c.amber : (ev.type === 'cut' ? c.down : c.up);
      markPoints.push({
        name: ev.title,
        coord: [ev.quarter, dram[qi]],
        symbol: 'pin',
        symbolSize: 28,
        itemStyle: { color: col },
        label: {
          show: true,
          position: (i % 2 === 0) ? 'top' : 'bottom',
          distance: 6,
          formatter: ev.title,
          fontSize: 10.5,
          fontWeight: 600,
          color: c.text,
          backgroundColor: c.evBg,
          borderColor: col,
          borderWidth: 1,
          borderRadius: 4,
          padding: [2, 5]
        }
      });
      markLines.push({ xAxis: ev.quarter, lineStyle: { type: 'dashed', color: col, opacity: 0.45 }, label: { show: false } });
    });

    var markAreas = [], dzStart = 0, dzEnd = 100;
    if (activePhaseIdx !== null && HIST.phases[activePhaseIdx]) {
      var ph = HIST.phases[activePhaseIdx];
      var i0 = Math.max(0, q.indexOf(ph.range[0]));
      var i1 = q.indexOf(ph.range[1]);
      if (i1 < 0) i1 = q.length - 1;
      markAreas.push([{ xAxis: q[i0], itemStyle: { color: c.areaHi } }, { xAxis: q[i1] }]);
      dzStart = Math.max(0, (i0 - 2) / (q.length - 1) * 100);
      dzEnd = Math.min(100, (i1 + 2) / (q.length - 1) * 100);
    }

    var evByQ = {};
    (HIST.events || []).forEach(function (e) { evByQ[e.quarter] = e; });

    var ch = getChart('chartCycle');
    if (priceMode === 'unit') {
      document.getElementById('cycleChartTitle').textContent = '💲 1TB NVMe SSD（美元/块）与 1GB DDR 颗粒（美元/GB）历史单价走势（2016–2026）';
      document.getElementById('cycleChartSub').textContent = '口径说明：1TB SSD 兼具 3D NAND 长期工艺通缩与供需周期波动；1GB DDR 于 2016–2023Q3 按 DDR4 8Gb 折算，2023Q4 起切换为 DDR5 16Gb 折算每 GB。';
      var unitMarkPoints = [];
      (HIST.events || []).forEach(function (ev, i) {
        var qi = q.indexOf(ev.quarter);
        if (qi < 0 || !ddr1gb[qi]) return;
        var col = ev.type === 'expand' ? c.amber : (ev.type === 'cut' ? c.down : c.up);
        unitMarkPoints.push({
          name: ev.title,
          coord: [ev.quarter, ddr1gb[qi]],
          symbol: 'pin',
          symbolSize: 26,
          itemStyle: { color: col },
          label: {
            show: true,
            position: (i % 2 === 0) ? 'top' : 'bottom',
            distance: 6,
            formatter: ev.title,
            fontSize: 10.5,
            fontWeight: 600,
            color: c.text,
            backgroundColor: c.evBg,
            borderColor: col,
            borderWidth: 1,
            borderRadius: 4,
            padding: [2, 5]
          }
        });
      });
      ch.setOption({
        backgroundColor: 'transparent',
        legend: { top: 4, textStyle: { color: c.sub, fontSize: 12 } },
        grid: { left: 56, right: 56, top: 56, bottom: 56 },
        tooltip: {
          trigger: 'axis',
          backgroundColor: c.tipBg, borderColor: c.tipBorder, borderWidth: 1,
          textStyle: { color: c.text, fontSize: 12 },
          formatter: function (ps) {
            if (!ps || !ps.length) return '';
            var qk = ps[0].axisValue;
            var qi = q.indexOf(qk);
            var ev = evByQ[qk];
            var gen = qk >= (HIST.ddr_gen_switch_quarter || '2023Q4') ? 'DDR5 16Gb 折算' : 'DDR4 8Gb 折算';
            var html = '<div style="font-weight:700;margin-bottom:4px">' + qk + '</div>' +
              '<div>1TB SSD 均价：<b style="color:' + c.blue + '">$' + fmt(ssd1tb[qi], 0) + ' / 块</b></div>' +
              '<div>1GB DDR 均价：<b style="color:' + c.up + '">$' + fmt(ddr1gb[qi], 2) + ' / GB</b> <span style="color:' + c.sub + '">(' + gen + ')</span></div>' +
              '<div style="color:' + c.sub + '">同期 CapEx/营收：' + capex[qi] + '%</div>';
            if (ev) {
              html += '<div style="margin-top:6px;padding-top:5px;border-top:1px dashed ' + c.tipBorder + ';max-width:260px;white-space:normal">' +
                '<b>📌 ' + esc(ev.title) + '</b><br><span style="color:' + c.sub + '">' + esc(ev.desc) + '</span></div>';
            }
            return html;
          }
        },
        xAxis: { type: 'category', data: q, axisLine: { lineStyle: { color: c.axis } }, axisLabel: { color: c.sub, fontSize: 11 } },
        yAxis: [
          {
            type: 'value', name: '1TB SSD ($/块)', nameTextStyle: { color: c.sub, fontSize: 11 },
            axisLabel: { color: c.sub, formatter: '${value}' }, splitLine: { lineStyle: { color: c.grid, type: 'solid', width: 1 } }
          },
          {
            type: 'value', name: '1GB DDR ($/GB)', min: 0, max: 10, nameTextStyle: { color: c.sub, fontSize: 11 },
            axisLabel: { color: c.sub, formatter: '${value}' }, splitLine: { show: false }
          }
        ],
        dataZoom: [
          { type: 'inside', start: dzStart, end: dzEnd },
          { type: 'slider', height: 20, bottom: 10, start: dzStart, end: dzEnd, borderColor: c.grid, textStyle: { color: c.sub } }
        ],
        series: [
          {
            name: '1TB NVMe SSD 均价（左轴 $）',
            type: 'line',
            data: ssd1tb,
            smooth: 0.25,
            symbolSize: 5,
            lineStyle: { color: c.blue, width: 2.6 },
            itemStyle: { color: c.blue },
            areaStyle: { color: 'rgba(26, 115, 232, 0.08)' },
            markArea: { silent: true, data: markAreas, animation: false }
          },
          {
            name: '1GB DDR 主流颗粒均价（右轴 $/GB）',
            type: 'line',
            yAxisIndex: 1,
            data: ddr1gb,
            smooth: 0.25,
            symbolSize: 5,
            lineStyle: { color: c.up, width: 2.8 },
            itemStyle: { color: c.up },
            markPoint: { data: unitMarkPoints, animation: false },
            markLine: {
              silent: true, symbol: 'none',
              data: [{ xAxis: HIST.ddr_gen_switch_quarter || '2023Q4', lineStyle: { type: 'dashed', color: c.purple, width: 1.5 }, label: { formatter: 'DDR4 → DDR5 切换', color: c.purple, fontSize: 10.5 } }]
            }
          }
        ]
      }, true);
      return;
    }

    document.getElementById('cycleChartTitle').textContent = '📉 DRAM / NAND 合约价周期 vs 行业 CapEx 强度与扩产/减产里程碑（2016–2026）';
    document.getElementById('cycleChartSub').textContent = '核心规律：高盈利触发大举扩产（CapEx/营收 > 35%）→ 经过 18~24 个月建厂与爬坡后新产能集中投放 → 供给过剩价格回落；低谷联合减产 + 砍 CapEx 逼出周期底部。';
    ch.setOption({
      backgroundColor: 'transparent',
      legend: { top: 4, textStyle: { color: c.sub, fontSize: 12 } },
      grid: { left: 54, right: 54, top: 56, bottom: 56 },
      tooltip: {
        trigger: 'axis',
        backgroundColor: c.tipBg, borderColor: c.tipBorder, borderWidth: 1,
        textStyle: { color: c.text, fontSize: 12 },
        formatter: function (ps) {
          if (!ps || !ps.length) return '';
          var qk = ps[0].axisValue;
          var qi = q.indexOf(qk);
          var ev = evByQ[qk];
          var html = '<div style="font-weight:700;margin-bottom:4px">' + qk + '</div>' +
            '<div>DRAM 合约价指数：<b style="color:' + c.up + '">' + dram[qi] + '</b></div>' +
            '<div>NAND 合约价指数：<b style="color:' + c.blue + '">' + nand[qi] + '</b></div>' +
            '<div>行业 CapEx/营收：<b style="color:' + c.amber + '">' + capex[qi] + '%</b></div>';
          if (ev) {
            html += '<div style="margin-top:6px;padding-top:5px;border-top:1px dashed ' + c.tipBorder + ';max-width:260px;white-space:normal">' +
              '<b>📌 ' + esc(ev.title) + '</b><br>' +
              '<span style="color:' + c.amber + '">' + esc(ev.lag_note) + '</span><br>' +
              '<span style="color:' + c.sub + '">' + esc(ev.desc) + '</span></div>';
          }
          return html;
        }
      },
      xAxis: { type: 'category', data: q, axisLine: { lineStyle: { color: c.axis } }, axisLabel: { color: c.sub, fontSize: 11 } },
      yAxis: [
        {
          type: 'value', name: '价格指数 (2016Q1=100)', nameTextStyle: { color: c.sub, fontSize: 11 },
          axisLabel: { color: c.sub }, splitLine: { lineStyle: { color: c.grid, type: 'solid', width: 1 } }
        },
        {
          type: 'value', name: 'CapEx/营收 (%)', min: 0, max: 55, nameTextStyle: { color: c.sub, fontSize: 11 },
          axisLabel: { color: c.sub, formatter: '{value}%' }, splitLine: { show: false }
        }
      ],
      dataZoom: [
        { type: 'inside', start: dzStart, end: dzEnd },
        { type: 'slider', height: 20, bottom: 10, start: dzStart, end: dzEnd, borderColor: c.grid, textStyle: { color: c.sub } }
      ],
      series: [
        {
          name: '行业 CapEx / 营收 (%)',
          type: 'bar',
          yAxisIndex: 1,
          data: capex,
          barMaxWidth: 16,
          itemStyle: {
            color: function (p) { return p.value >= 35 ? 'rgba(217,119,6,0.36)' : 'rgba(148,163,184,0.24)'; },
            borderRadius: [3, 3, 0, 0]
          },
          markLine: {
            silent: true, symbol: 'none',
            data: [{ yAxis: 35, lineStyle: { type: 'dotted', color: c.amber }, label: { formatter: '35% 过度扩产警戒线', color: c.amber, fontSize: 10 } }]
          }
        },
        {
          name: 'DRAM 合约价指数',
          type: 'line',
          data: dram,
          smooth: 0.25,
          symbolSize: 5,
          lineStyle: { color: c.up, width: 2.8 },
          itemStyle: { color: c.up },
          markPoint: { data: markPoints, animation: false },
          markLine: { silent: true, symbol: 'none', data: markLines, animation: false },
          markArea: { silent: true, data: markAreas, animation: false }
        },
        {
          name: 'NAND 合约价指数',
          type: 'line',
          data: nand,
          smooth: 0.25,
          symbolSize: 4,
          lineStyle: { color: c.blue, width: 2.2 },
          itemStyle: { color: c.blue }
        }
      ]
    }, true);
  }

  function renderMakersTab() {
    var c = tc();
    var list = (SNAP.companies || []).slice().sort(function (a, b) {
      return (b.mcap_usd_b || 0) - (a.mcap_usd_b || 0);
    });
    var fx = SNAP.fx_rates || {};
    document.getElementById('fxNote').textContent =
      '实时折算汇率：1 USD ≈ ' + fmt(fx.KRW, 1) + ' KRW · ' + fmt(fx.JPY, 1) + ' JPY · ' + fmt(fx.CNY, 2) + ' CNY';

    document.getElementById('makersTableBody').innerHTML = list.map(function (co) {
      var yoyCls = (co.yoy_pct || 0) >= 0 ? 'pill-up' : 'pill-down';
      var peHtml = co.pe_ttm == null ? '--' : (
        (co.pe_ttm > 0 && co.pe_ttm < 14 && (co.pb || 0) >= 2.5)
          ? '<span class="pill pill-warn" title="低PE+较高PB：警惕周期景气高位估值陷阱">' + fmt(co.pe_ttm, 2) + 'x ⚠️</span>'
          : fmt(co.pe_ttm, 2) + 'x'
      );
      var curSym = { USD: '$', KRW: '₩', JPY: '¥', CNY: '¥' }[co.currency] || '';
      return '<tr>' +
        '<td><b>' + esc(co.name) + '</b></td>' +
        '<td>' + esc(co.ticker) + ' <span style="color:var(--muted)">(' + (co.group === 'global' ? '全球原厂' : 'A股链') + ')</span></td>' +
        '<td>' + curSym + (co.price != null ? Number(co.price).toLocaleString() : '--') + '</td>' +
        '<td>' + (co.yoy_pct != null ? '<span class="pill ' + yoyCls + '">' + (co.yoy_pct >= 0 ? '+' : '') + fmt(co.yoy_pct, 1) + '%</span>' : '--') + '</td>' +
        '<td><b>$' + fmt(co.mcap_usd_b, 1) + 'B</b></td>' +
        '<td>' + peHtml + '</td>' +
        '<td>' + (co.pb != null ? fmt(co.pb, 2) + 'x' : '--') + '</td>' +
        '<td style="color:var(--sub)">' + esc(co.business) + '</td>' +
      '</tr>';
    }).join('');

    // 2016–2026 三大原厂历史 PE / PB 走势（最新季度自动对齐实时抓取估值）
    var vh = HIST.valuation_history || {};
    var byKey = {};
    list.forEach(function (co) { byKey[co.key] = co; });
    var vhKeys = ['mu', 'skhynix', 'samsung'];
    var vhColors = { mu: c.up, skhynix: c.blue, samsung: c.amber };
    var vhSeries = vhKeys.filter(function (k) { return vh[k]; }).map(function (k) {
      var arr = (vh[k][valHistMode] || []).slice();
      var liveCo = byKey[k];
      var liveVal = liveCo ? (valHistMode === 'pb' ? liveCo.pb : liveCo.pe_ttm) : null;
      if (arr.length && liveVal != null && liveVal > 0) arr[arr.length - 1] = liveVal;
      return {
        name: vh[k].name,
        type: 'line',
        data: arr,
        smooth: 0.2,
        connectNulls: false,
        symbolSize: 4,
        lineStyle: { width: 2.5, color: vhColors[k] },
        itemStyle: { color: vhColors[k] }
      };
    });
    document.getElementById('valHistTitle').textContent = valHistMode === 'pb'
      ? '📊 2016–2026 三大存储原厂历史 PB (市净率) 走势'
      : '📊 2016–2026 三大存储原厂历史 PE (TTM) 走势（亏损季自动断开）';
    document.getElementById('valHistSub').textContent = valHistMode === 'pb'
      ? '对照可见：每轮周期底部三大原厂 PB 均回落至 1.0x~1.4x 区间，而在景气高潮期 PB 大幅抬升。'
      : '对照可见：2018Q3、2022Q2 及 2026 景气高位 PE 均被压至 4x~11x 极低区间；2023 周期底部则因亏损出现断点。';
    var chVh = getChart('chartValHist');
    chVh.setOption({
      backgroundColor: 'transparent',
      legend: { top: 2, textStyle: { color: c.sub, fontSize: 12 } },
      grid: { left: 50, right: 24, top: 42, bottom: 48 },
      tooltip: {
        trigger: 'axis',
        backgroundColor: c.tipBg, borderColor: c.tipBorder, borderWidth: 1,
        textStyle: { color: c.text, fontSize: 12 },
        valueFormatter: function (v) { return v == null ? '亏损/无PE' : (Number(v).toFixed(2) + 'x'); }
      },
      xAxis: { type: 'category', data: HIST.quarters, axisLine: { lineStyle: { color: c.axis } }, axisLabel: { color: c.sub, fontSize: 11 } },
      yAxis: {
        type: 'value',
        name: valHistMode === 'pb' ? 'PB (倍)' : 'PE (TTM 倍)',
        nameTextStyle: { color: c.sub, fontSize: 11 },
        axisLabel: { color: c.sub, formatter: '{value}x' },
        splitLine: { lineStyle: { color: c.grid, type: 'solid', width: 1 } }
      },
      dataZoom: [
        { type: 'inside', start: 0, end: 100 },
        { type: 'slider', height: 18, bottom: 8, borderColor: c.grid, textStyle: { color: c.sub } }
      ],
      series: vhSeries.map(function (s, idx) {
        if (idx === 0) {
          var boomBg = isDark() ? 'rgba(248, 113, 113, 0.13)' : 'rgba(217, 48, 37, 0.08)';
          var botBg  = isDark() ? 'rgba(52, 211, 153, 0.13)'  : 'rgba(24, 128, 56, 0.08)';
          s.markArea = {
            silent: true,
            label: { show: true, position: 'insideTop', fontSize: 10, fontWeight: 600, distance: 4 },
            data: [
              [{ name: '周期底', xAxis: '2016Q1', itemStyle: { color: botBg }, label: { color: c.down } }, { xAxis: '2016Q2' }],
              [{ name: '高景气', xAxis: '2017Q2', itemStyle: { color: boomBg }, label: { color: c.up } }, { xAxis: '2018Q3' }],
              [{ name: '周期底', xAxis: '2019Q1', itemStyle: { color: botBg }, label: { color: c.down } }, { xAxis: '2019Q4' }],
              [{ name: '高景气', xAxis: '2021Q1', itemStyle: { color: boomBg }, label: { color: c.up } }, { xAxis: '2022Q1' }],
              [{ name: '史诗大底', xAxis: '2022Q4', itemStyle: { color: botBg }, label: { color: c.down } }, { xAxis: '2023Q3' }],
              [{ name: 'AI高景气', xAxis: '2025Q2', itemStyle: { color: boomBg }, label: { color: c.up } }, { xAxis: '2026Q4' }]
            ]
          };
        }
        if (idx === 0 && valHistMode === 'pb') {
          s.markLine = {
            silent: true, symbol: 'none',
            data: [{ yAxis: 1.2, lineStyle: { type: 'dotted', color: c.down }, label: { formatter: '1.2x 历史底部参考', color: c.down, fontSize: 10 } }]
          };
        } else if (idx === 0 && valHistMode === 'pe') {
          s.markLine = {
            silent: true, symbol: 'none',
            data: [{ yAxis: 10, lineStyle: { type: 'dotted', color: c.amber }, label: { formatter: '10x 低PE警示线', color: c.amber, fontSize: 10 } }]
          };
        }
        return s;
      })
    }, true);

    // PE vs PB 气泡图
    var pts = list.filter(function (x) { return x.pe_ttm != null && x.pe_ttm > 0 && x.pe_ttm < 80 && x.pb != null && x.pb > 0 && x.pb < 25; });
    var ch1 = getChart('chartPePb');
    ch1.setOption({
      backgroundColor: 'transparent',
      grid: { left: 50, right: 24, top: 34, bottom: 42 },
      tooltip: {
        backgroundColor: c.tipBg, borderColor: c.tipBorder, borderWidth: 1, textStyle: { color: c.text, fontSize: 12 },
        formatter: function (p) {
          var co = p.data.co;
          return '<b>' + esc(co.name) + ' (' + esc(co.ticker) + ')</b><br>' +
            'PE(TTM): <b>' + fmt(co.pe_ttm, 2) + 'x</b> · PB: <b>' + fmt(co.pb, 2) + 'x</b><br>' +
            '总市值: <b>$' + fmt(co.mcap_usd_b, 1) + 'B</b>';
        }
      },
      xAxis: { name: 'PE (TTM)', nameLocation: 'middle', nameGap: 24, nameTextStyle: { color: c.sub }, axisLabel: { color: c.sub }, splitLine: { lineStyle: { color: c.grid, type: 'solid', width: 1 } } },
      yAxis: { name: 'PB (市净率)', nameTextStyle: { color: c.sub }, axisLabel: { color: c.sub }, splitLine: { lineStyle: { color: c.grid, type: 'solid', width: 1 } } },
      series: [{
        type: 'scatter',
        data: pts.map(function (co) {
          var sz = Math.max(14, Math.min(54, Math.sqrt(co.mcap_usd_b || 10) * 1.9));
          return {
            value: [co.pe_ttm, co.pb],
            symbolSize: sz,
            co: co,
            itemStyle: { color: co.group === 'global' ? c.up : c.blue, opacity: 0.78 }
          };
        }),
        label: { show: true, position: 'top', formatter: function (p) { return p.data.co.name; }, color: c.text, fontSize: 11 }
      }]
    }, true);

    // 市值柱状图
    var ch2 = getChart('chartMcapBar');
    var top8 = list.slice(0, 9).reverse();
    ch2.setOption({
      backgroundColor: 'transparent',
      grid: { left: 76, right: 54, top: 18, bottom: 28 },
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' }, backgroundColor: c.tipBg, borderColor: c.tipBorder, textStyle: { color: c.text } },
      xAxis: { type: 'value', name: '$B', nameTextStyle: { color: c.sub }, axisLabel: { color: c.sub }, splitLine: { lineStyle: { color: c.grid, type: 'solid', width: 1 } } },
      yAxis: { type: 'category', data: top8.map(function (x) { return x.name; }), axisLabel: { color: c.text, fontSize: 11.5 }, axisLine: { lineStyle: { color: c.axis } } },
      series: [{
        type: 'bar',
        data: top8.map(function (x) {
          return { value: x.mcap_usd_b, itemStyle: { color: x.group === 'global' ? c.blue : c.amber, borderRadius: [0, 4, 4, 0] } };
        }),
        barMaxWidth: 20,
        label: { show: true, position: 'right', formatter: '${c}B', color: c.text, fontSize: 11 }
      }]
    }, true);
  }

  function renderMcapTrendTab() {
    var c = tc();
    var mh = SNAP.mcap_history || {};
    var months = mh.months || [];
    var sObj = mh.series || {};
    var nameMap = {};
    (SNAP.companies || []).forEach(function (co) { nameMap[co.key] = co.name; });
    var palette = [c.up, c.blue, c.amber, c.down, c.purple, c.cyan, c.pink];
    var keys = Object.keys(sObj);

    var series = keys.map(function (k, idx) {
      var arr = sObj[k] || [];
      var data = arr;
      if (mcapMode === 'norm') {
        var base = null;
        for (var i = 0; i < arr.length; i++) {
          if (arr[i] != null && arr[i] > 0) { base = arr[i]; break; }
        }
        data = arr.map(function (v) { return (v != null && base) ? Number((v / base * 100).toFixed(1)) : null; });
      }
      return {
        name: nameMap[k] || k,
        type: 'line',
        data: data,
        smooth: 0.2,
        showSymbol: false,
        lineStyle: { width: 2.4, color: palette[idx % palette.length] },
        itemStyle: { color: palette[idx % palette.length] }
      };
    });

    var ch = getChart('chartMcapTrend');
    ch.setOption({
      backgroundColor: 'transparent',
      legend: { top: 4, textStyle: { color: c.sub, fontSize: 12 } },
      grid: { left: 60, right: 24, top: 44, bottom: 54 },
      tooltip: {
        trigger: 'axis',
        backgroundColor: c.tipBg, borderColor: c.tipBorder, borderWidth: 1,
        textStyle: { color: c.text, fontSize: 12 },
        valueFormatter: function (v) {
          if (v == null) return '--';
          return mcapMode === 'abs' ? ('$' + Number(v).toFixed(1) + 'B') : (Number(v).toFixed(1));
        }
      },
      xAxis: { type: 'category', data: months, axisLine: { lineStyle: { color: c.axis } }, axisLabel: { color: c.sub, fontSize: 11 } },
      yAxis: {
        type: 'value',
        name: mcapMode === 'abs' ? '总市值（十亿美元 $B）' : '相对走势（起点=100）',
        nameTextStyle: { color: c.sub, fontSize: 11 },
        axisLabel: { color: c.sub, formatter: mcapMode === 'abs' ? '${value}B' : '{value}' },
        splitLine: { lineStyle: { color: c.grid, type: 'solid', width: 1 } }
      },
      dataZoom: [
        { type: 'inside', start: 0, end: 100 },
        { type: 'slider', height: 20, bottom: 10, borderColor: c.grid, textStyle: { color: c.sub } }
      ],
      series: series
    }, true);
  }

  function renderActive() {
    document.querySelectorAll('.panel').forEach(function (p) { p.classList.remove('active'); });
    var target = document.getElementById('panel-' + activeTab);
    if (target) target.classList.add('active');
    if (activeTab === 'cycle') renderCycleTab();
    else if (activeTab === 'makers') renderMakersTab();
    else if (activeTab === 'mcap') renderMcapTrendTab();
    setTimeout(function () {
      Object.values(charts).forEach(function (ch) { if (ch) ch.resize(); });
    }, 30);
  }

  document.getElementById('subTabs').addEventListener('click', function (ev) {
    var btn = ev.target && ev.target.closest ? ev.target.closest('.sub-tab') : null;
    if (!btn) return;
    var tab = btn.getAttribute('data-tab');
    if (!tab || tab === activeTab) return;
    activeTab = tab;
    document.querySelectorAll('.sub-tab').forEach(function (b) {
      b.classList.toggle('active', b.getAttribute('data-tab') === tab);
    });
    if (tab !== 'cycle') {
      document.getElementById('resetPhaseBtn').classList.remove('show');
      unmountXVideo();
    } else if (pageVisible && !document.hidden) {
      setTimeout(mountXVideo, 120);
    }
    renderActive();
  });

  document.getElementById('priceModeGroup').addEventListener('click', function (ev) {
    var btn = ev.target && ev.target.closest ? ev.target.closest('.toggle-btn') : null;
    if (!btn) return;
    var mode = btn.getAttribute('data-mode');
    if (!mode || mode === priceMode) return;
    priceMode = mode;
    document.querySelectorAll('#priceModeGroup .toggle-btn').forEach(function (b) {
      b.classList.toggle('active', b.getAttribute('data-mode') === mode);
    });
    renderCycleTab();
  });

  document.getElementById('valHistModeGroup').addEventListener('click', function (ev) {
    var btn = ev.target && ev.target.closest ? ev.target.closest('.toggle-btn') : null;
    if (!btn) return;
    var mode = btn.getAttribute('data-mode');
    if (!mode || mode === valHistMode) return;
    valHistMode = mode;
    document.querySelectorAll('#valHistModeGroup .toggle-btn').forEach(function (b) {
      b.classList.toggle('active', b.getAttribute('data-mode') === mode);
    });
    renderMakersTab();
  });

  document.getElementById('mcapModeGroup').addEventListener('click', function (ev) {
    var btn = ev.target && ev.target.closest ? ev.target.closest('.toggle-btn') : null;
    if (!btn) return;
    var mode = btn.getAttribute('data-mode');
    if (!mode || mode === mcapMode) return;
    mcapMode = mode;
    document.querySelectorAll('#mcapModeGroup .toggle-btn').forEach(function (b) {
      b.classList.toggle('active', b.getAttribute('data-mode') === mode);
    });
    renderMcapTrendTab();
  });

  document.getElementById('resetPhaseBtn').addEventListener('click', function () {
    activePhaseIdx = null;
    renderCycleTab();
  });

  var pageVisible = true;
  window.addEventListener('message', function (ev) {
    var d = ev && ev.data;
    if (!d) return;
    if (d.type === 'cftc-theme' && (d.theme === 'dark' || d.theme === 'light')) {
      document.documentElement.setAttribute('data-theme', d.theme);
      renderActive();
      if (xVideoLoaded && pageVisible && activeTab === 'cycle') mountXVideo();
    } else if (d.type === 'page-visibility') {
      pageVisible = !!d.active;
      if (!pageVisible) {
        unmountXVideo();
      } else if (activeTab === 'cycle' && !document.hidden) {
        setTimeout(mountXVideo, 120);
      }
    }
  });

  document.addEventListener('visibilitychange', function () {
    if (document.hidden) {
      unmountXVideo();
    } else if (pageVisible && activeTab === 'cycle') {
      setTimeout(mountXVideo, 120);
    }
  });

  // X (Twitter) 官方视频嵌入（仅在存储页激活时挂载，切离页面或标签时立即卸载停播）
  var X_TWEET_ID = '2127640405051388259';
  var X_TWEET_URL = 'https://twitter.com/CryptoSociety42/status/2127640405051388259';
  var xVideoLoaded = false;
  var xMountSeq = 0;

  function unmountXVideo() {
    xMountSeq++;
    xVideoLoaded = false;
    var st = document.getElementById('xVideoStage');
    if (st) {
      st.classList.remove('loaded');
      st.innerHTML = '<span style="color:var(--muted);font-size:12px">已暂停（返回存储页自动恢复）</span>';
    }
  }

  function ensureTwitterWidgets(cb) {
    if (window.twttr && window.twttr.widgets) { cb(); return; }
    var existing = document.getElementById('twttr-widgets-js');
    if (existing) {
      existing.addEventListener('load', cb, { once: true });
      return;
    }
    var s = document.createElement('script');
    s.id = 'twttr-widgets-js';
    s.async = true;
    s.src = 'https://platform.twitter.com/widgets.js';
    s.charset = 'utf-8';
    s.onload = cb;
    s.onerror = function () {
      var st = document.getElementById('xVideoStage');
      if (st) {
        st.classList.remove('loaded');
        st.innerHTML = '<span style="color:var(--sub)">当前网络无法加载 X 嵌入组件，请点击右上角「在 X 原帖打开 ↗」观看。</span>';
      }
    };
    document.body.appendChild(s);
  }

  function mountXVideo() {
    var st = document.getElementById('xVideoStage');
    if (!st || !pageVisible || activeTab !== 'cycle' || document.hidden) return;
    var seq = ++xMountSeq;
    xVideoLoaded = true;
    st.classList.remove('loaded');
    st.innerHTML = '<span style="color:var(--sub)">⏳ 正在加载视频...</span>';
    ensureTwitterWidgets(function () {
      if (seq !== xMountSeq || !pageVisible || activeTab !== 'cycle' || document.hidden) return;
      if (!window.twttr || !window.twttr.widgets) return;
      st.innerHTML = '';
      var theme = isDark() ? 'dark' : 'light';
      window.twttr.widgets.createTweet(X_TWEET_ID, st, {
        theme: theme,
        align: 'center',
        dnt: true,
        lang: 'zh-cn'
      }).then(function (el) {
        if (seq !== xMountSeq || !pageVisible || activeTab !== 'cycle' || document.hidden) {
          unmountXVideo();
          return;
        }
        if (el) {
          st.classList.add('loaded');
        } else {
          st.innerHTML = '<blockquote class="twitter-tweet" data-theme="' + theme + '"><a href="' + X_TWEET_URL + '">在 X 查看原帖视频 ↗</a></blockquote>';
        }
      });
    });
  }

  window.addEventListener('resize', function () {
    Object.values(charts).forEach(function (ch) { if (ch) ch.resize(); });
  });

  document.getElementById('updatedNote').textContent = '行情更新: ' + (SNAP.updated_at || '');
  document.getElementById('footnote').textContent = HIST.note || '';
  renderActive();
  // 图表渲染完成后异步挂载 X 播放器，不影响上方图表首屏展示
  setTimeout(mountXVideo, 150);
})();
</script>
</body>
</html>
"""


def generate_storage_dashboard() -> str:
    hist = load_json(HISTORY_FILE, {})
    if not hist or not hist.get("quarters"):
        raise RuntimeError(f"缺少或无效的行业历史数据文件: {HISTORY_FILE}")

    snap = collect_market_snapshot()
    snap_js = json.dumps(snap, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    hist_js = json.dumps(hist, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html_out = HTML_TEMPLATE.replace("__SNAP_JSON__", snap_js).replace("__HIST_JSON__", hist_js)

    os.makedirs(os.path.dirname(OUTPUT_HTML) or ".", exist_ok=True)
    tmp = OUTPUT_HTML + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(html_out)
    os.replace(tmp, OUTPUT_HTML)
    ok_cnt = sum(1 for c in snap.get("companies", []) if c.get("mcap_usd_b"))
    print(f"✅ 存储周期面板已生成: {OUTPUT_HTML}（{len(html_out):,} 字符 · {ok_cnt}/{len(COMPANIES)} 家公司实时估值）")
    return OUTPUT_HTML


def main() -> int:
    try:
        generate_storage_dashboard()
        return 0
    except Exception as e:
        print(f"❌ 生成存储周期面板失败: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
