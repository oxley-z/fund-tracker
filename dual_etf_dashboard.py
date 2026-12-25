"""
沪深两市宽基 ETF 份额监控（断点续传 + 断网保存 + 增量更新）
支持上海证券交易所(SSE)和深圳证券交易所(SZSE)
依赖安装：pip install requests plotly openpyxl pandas

运行方式：python dual_etf_dashboard.py
脚本启动时自动判断运行模式：

  【历史下载模式】无 checkpoint 或历史尚未抓完
    从今天/断点起向过去方向逐日抓至 2022-01-01
    每成功一天立即写断点；Ctrl+C 或断网自动保存

  【增量更新模式】checkpoint 存在且 note 含"完成"
    找到已有数据的最新日期，从次日起正向抓到今天
    新数据追加合并，重新生成 HTML + Excel

输出：web/dual_final_dashboard.html  交互看板（已并入 main.py 主页面）
      data/dual_checkpoint.json     进度文件（永久保留）
      data/shindex_checkpoint.json  上证指数缓存
"""

import requests
import base64
import json
import time
import os
import re
import sys
import warnings
import webbrowser
import pandas as pd
import akshare as ak
from io import BytesIO
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

# ── 1. 配置 ────────────────────────────────────────────────────────────────────

# ── ETF 池：中央汇金 2025 年报前十大持有人名单（20 只宽基） ───────────────────
# 名单依据：2025 年报（2026-03 披露）前十大持有人中出现「中央汇金投资 / 中央汇金资管 /
# 汇金资管单一资产管理计划」的宽基 ETF。2026-05-01 起信披新规不再强制披露前十大持有人，
# 名单自此无法更新，仅作历史标签使用；单只持仓份额从证券之星十大持有人页回填（见 fetch_huijin）。
ETF_UNIVERSE = [
    ('510300', '沪深300ETF华泰柏瑞', '沪深300',    'SSE'),
    ('159915', '创业板ETF易方达',   '创业板指',   'SZSE'),
    ('510310', '沪深300ETF易方达',  '沪深300',    'SSE'),
    ('510330', '沪深300ETF华夏',    '沪深300',    'SSE'),
    ('510500', '中证500ETF南方',    '中证500',    'SSE'),
    ('159919', '沪深300ETF嘉实',    '沪深300',    'SZSE'),
    ('512100', '中证1000ETF南方',   '中证1000',   'SSE'),
    ('588080', '科创50ETF易方达',   '科创50',     'SSE'),
    ('510050', '上证50ETF华夏',     '上证50',     'SSE'),
    ('159952', '创业板ETF广发',     '创业板指',   'SZSE'),
    ('510180', '上证180ETF华安',    '上证180',    'SSE'),
    ('588050', '科创50ETF工银',     '科创50',     'SSE'),
    ('159922', '中证500ETF嘉实',    '中证500',    'SZSE'),
    ('159845', '中证1000ETF华夏',   '中证1000',   'SZSE'),
    ('560010', '中证1000ETF广发',   '中证1000',   'SSE'),
    ('512500', '中证500ETF华夏',    '中证500',    'SSE'),
    ('515800', '中证800ETF汇添富',  '中证800',    'SSE'),
    ('159901', '深证100ETF易方达',  '深证100',    'SZSE'),
    ('159629', '中证1000ETF富国',   '中证1000',   'SZSE'),
    ('510230', '金融ETF国泰',       '上证180金融', 'SSE'),
]
ETF_META = {c: {'name': n, 'index': i, 'market': m} for c, n, i, m in ETF_UNIVERSE}
SSE_ETF_MAP  = {c: n for c, n, i, m in ETF_UNIVERSE if m == 'SSE'}
SZSE_ETF_MAP = {c: n for c, n, i, m in ETF_UNIVERSE if m == 'SZSE'}

TARGET_DAYS      = 1500
CUTOFF_DATE      = datetime(2022, 1, 1)
HISTORY_START_DATE = '2022-01-04'  # 2022 年首个 A 股交易日
OUTPUT_HTML      = os.path.join('web', 'dual_final_dashboard.html')
CHECKPOINT       = os.path.join('data', 'dual_checkpoint.json')
os.makedirs(os.path.dirname(OUTPUT_HTML), exist_ok=True)
os.makedirs(os.path.dirname(CHECKPOINT), exist_ok=True)
MAX_NET_FAILURES = 5
NET_RETRY_WAIT   = 3
CHECKPOINT_VERSION = 2
SZSE_HISTORY_CHUNK_DAYS = 170
BEIJING_TZ = timezone(timedelta(hours=8))
HTTP_SESSION = requests.Session()
HTTP_SESSION.trust_env = False
OFFICIAL_EXCHANGE_HOSTS = {'query.sse.com.cn', 'www.szse.cn'}

# 请求头
HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
    'Referer':    'https://www.sse.com.cn/',
    'Accept':     '*/*',
}

# 上证指数配置
SHINDEX_CHECKPOINT = os.path.join('data', 'shindex_checkpoint.json')
SHINDEX_SOHU_URL   = (
    'http://q.stock.sohu.com/hisHq'
    '?code=zs_000001'
    '&start=20220101'
    '&end=99991231'
    '&stat=1&order=D&period=d'
    '&callback=historySearchHandler&rt=jsonp'
)
SHINDEX_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
    'Referer':    'http://q.stock.sohu.com/',
    'Accept':     '*/*',
}
SHARES_PER_YI = {
    # 上交所规模表单位为万份；深交所日频规模表单位为份。
    'SSE': 10_000.0,
    'SZSE': 100_000_000.0,
}

# ── 2. 断点工具 ────────────────────────────────────────────────────────────────

def load_checkpoint():
    if not os.path.exists(CHECKPOINT):
        return [], None
    try:
        with open(CHECKPOINT, 'r', encoding='utf-8') as f:
            data = json.load(f)
        results   = data.get('results', [])
        last_date = data.get('last_date', None)
        note      = data.get('note', '')
        print(f'📂 断点文件：{len(results)} 个交易日 | 最早 {last_date} | 备注: {note}')
        return results, last_date
    except Exception as e:
        print(f'  [警告] 断点文件读取失败，重新开始: {e}')
        return [], None


def save_checkpoint(results, note=''):
    """原子写入断点文件，永久保留。"""
    if not results:
        return
    dates     = [r['date'] for r in results]
    last_date = min(dates)   # 最早（历史最远）
    first_date = max(dates)  # 最新（最近今天）

    # 过滤：仅保留 ETF_MAP 中的 ETF，且只存 SEC_CODE + TOT_VOL 字段
    tracked_codes = set(list(SSE_ETF_MAP.keys()) + list(SZSE_ETF_MAP.keys()))
    slim_results = []
    for day in results:
        slim_items = []
        for item in day.get('items', []):
            code = str(item.get('SEC_CODE', '')).strip()
            if code in tracked_codes:
                slim_items.append({
                    'SEC_CODE': code,
                    'TOT_VOL':  item.get('TOT_VOL'),
                    'exchange': item.get('exchange', 'SSE'),  # 标记交易所
                })
        slim_results.append({'date': day['date'], 'items': slim_items})

    tmp = CHECKPOINT + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump({
            'version':    CHECKPOINT_VERSION,
            'sources':    {'SSE': 'official_etf_scale', 'SZSE': 'official_daily_scale'},
            'last_date':  last_date,
            'first_date': first_date,
            'count':      len(slim_results),
            'saved_at':   datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'note':       note,
            'results':    slim_results,
        }, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(tmp, CHECKPOINT)


def today_str():
    """返回北京时间当天日期字符串 YYYY-MM-DD。"""
    return datetime.now(BEIJING_TZ).strftime('%Y-%m-%d')


def today_beijing():
    """返回北京时间当天零点（无时区，便于与交易日字符串比较）。"""
    return datetime.now(BEIJING_TZ).replace(
        hour=0, minute=0, second=0, microsecond=0, tzinfo=None
    )


def get_existing_dates():
    """返回含上交所真实数据的交易日集合，排除周末误采集记录。"""
    if not os.path.exists(CHECKPOINT):
        return set()
    try:
        with open(CHECKPOINT, 'r', encoding='utf-8') as f:
            results = json.load(f).get('results', [])
        return {
            r['date'] for r in results
            if any(str(item.get('SEC_CODE', '')).strip() in SSE_ETF_MAP
                   for item in r.get('items', []))
        }
    except Exception:
        return set()


def read_latest_date():
    """读取 checkpoint 中最新（最大）的日期。"""
    try:
        with open(CHECKPOINT, 'r', encoding='utf-8') as f:
            return json.load(f).get('first_date', None)
    except Exception:
        return None


def read_all_results():
    try:
        with open(CHECKPOINT, 'r', encoding='utf-8') as f:
            return json.load(f).get('results', [])
    except Exception:
        return []


def read_checkpoint_version():
    try:
        with open(CHECKPOINT, 'r', encoding='utf-8') as f:
            return int(json.load(f).get('version', 1))
    except Exception:
        return 1


def is_weekday(date_str):
    try:
        return datetime.strptime(date_str, '%Y-%m-%d').weekday() < 5
    except (TypeError, ValueError):
        return False

# ── 3. 网络请求 ────────────────────────────────────────────────────────────────

def is_network_error(e):
    msg = str(e).lower()
    return any(k in msg for k in (
        'connectionerror', 'timeout', 'max retries', 'connection reset',
        'remotedisconnected', 'network', 'proxy', 'nodename nor servname',
        'name or service not known', 'failed to establish',
    ))


def is_transient_api_error(payload):
    """识别交易所临时业务错误，避免将其静默当成当日无数据。"""
    if not isinstance(payload, dict):
        return False
    error_text = ' '.join(
        str(payload.get(key, ''))
        for key in ('error', 'message', 'errorType')
    ).lower()
    return any(marker in error_text for marker in (
        'system error',
        'try again later',
        'exceptioninterceptor',
        'service unavailable',
    ))


PROXY_SCHEMES = ('http', 'https', 'socks5', 'socks5h')
LAST_NETWORK_ERRORS = {}


def remember_network_error(source, error):
    """记录最近一次网络异常摘要，供重试结束后的日志定位问题。"""
    LAST_NETWORK_ERRORS[source] = str(error).replace('\n', ' ')[:500]


def normalize_proxy_url(value, source_name):
    """清理 Secret 值并校验代理 URL，返回可交给 requests 的地址。"""
    proxy_url = str(value or '').strip()
    if len(proxy_url) >= 2 and proxy_url[0] == proxy_url[-1] and proxy_url[0] in ('"', "'"):
        proxy_url = proxy_url[1:-1].strip()
    if not proxy_url:
        raise ValueError(f'{source_name} 为空')

    try:
        parsed = urlsplit(proxy_url)
        port = parsed.port
    except ValueError as e:
        raise ValueError(f'{source_name} 不是有效的代理 URL: {e}') from e
    if parsed.scheme.lower() not in PROXY_SCHEMES:
        raise ValueError(
            f'{source_name} 必须以 http://、https://、socks5:// 或 socks5h:// 开头'
        )
    if not parsed.hostname:
        raise ValueError(f'{source_name} 缺少主机名')
    if parsed.path not in ('', '/') or parsed.query or parsed.fragment:
        raise ValueError(f'{source_name} 只能填写代理地址，不应包含路径、查询参数或片段')
    if port is not None and not 1 <= port <= 65535:
        raise ValueError(f'{source_name} 的端口必须在 1-65535 之间')
    return proxy_url


def read_exchange_proxy():
    """优先读取 EXCHANGE_PROXY_B64，并兼容明文 EXCHANGE_PROXY。"""
    encoded = str(os.environ.get('EXCHANGE_PROXY_B64', '') or '').strip()
    if not encoded:
        plain = os.environ.get('EXCHANGE_PROXY', '')
        if plain.strip():
            return normalize_proxy_url(plain, 'EXCHANGE_PROXY')
        return ''
    if encoded[0] in ('"', "'") and len(encoded) >= 2 and encoded[-1] == encoded[0]:
        encoded = encoded[1:-1].strip()
    encoded = encoded.strip('"\' \t\r\n')
    if urlsplit(encoded).scheme.lower() in PROXY_SCHEMES:
        return normalize_proxy_url(encoded, 'EXCHANGE_PROXY_B64')

    encoded = ''.join(encoded.split())
    padded = encoded + '=' * (-len(encoded) % 4)
    try:
        decoded = base64.b64decode(padded, validate=True).decode('utf-8').strip()
    except (ValueError, UnicodeDecodeError) as e:
        raise ValueError('EXCHANGE_PROXY_B64 不是有效的 Base64 文本') from e
    return normalize_proxy_url(decoded, 'EXCHANGE_PROXY_B64 解码值')


def get_exchange_proxies(url):
    """
    交易所官方接口只在中国大陆稳定开放。
    CI 可通过 EXCHANGE_PROXY_B64 指定大陆出口，本地默认仍直连。
    """
    proxy_url = read_exchange_proxy()
    hostname = urlsplit(url).hostname or ''
    if not proxy_url or hostname not in OFFICIAL_EXCHANGE_HOSTS:
        return None
    return {'http': proxy_url, 'https': proxy_url}


def proxy_display_name(proxy_url):
    """返回不含用户凭据的代理地址，供日志使用。"""
    try:
        parsed = urlsplit(proxy_url)
        host = parsed.hostname or ''
        if ':' in host:
            host = f'[{host}]'
        return f'{parsed.scheme}://{host}' + (f':{parsed.port}' if parsed.port else '')
    except ValueError:
        return '<invalid proxy>'


def exchange_request(method, url, **kwargs):
    """访问交易所官方接口；配置 EXCHANGE_PROXY_B64 时经大陆代理请求。"""
    request_kwargs = dict(kwargs)
    proxy_url = read_exchange_proxy()
    proxies = get_exchange_proxies(url)
    if proxies:
        request_kwargs['proxies'] = proxies
    try:
        response = HTTP_SESSION.request(method, url, **request_kwargs)
        response.raise_for_status()
        return response
    except requests.RequestException as e:
        proxy_note = ''
        if proxies:
            proxy_note = f'（经 EXCHANGE_PROXY_B64={proxy_display_name(proxy_url)}）'
        print(f'   [请求失败] {method} {url}{proxy_note}: {e}')
        raise RuntimeError(f'交易所请求失败{proxy_note}: {e}') from e


def fetch_sse_day(date_str):
    """获取上海证券交易所ETF数据"""
    proxy_url = read_exchange_proxy()
    ts  = int(time.time() * 1000)
    url = (
        'https://query.sse.com.cn/commonQuery.do'
        f'?isPagination=true&pageHelp.pageSize=1000'
        f'&sqlId=COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L'
        f'&STAT_DATE={date_str}&_{ts}'
    )
    try:
        resp = exchange_request('GET', url, headers=HEADERS, timeout=20)
        try:
            payload = resp.json()
        except ValueError as e:
            print(
                f'   [上交所] {date_str} 返回非 JSON '
                f'(HTTP {resp.status_code}, Content-Type={resp.headers.get("Content-Type", "")}, '
                f'{len(resp.content)} bytes)'
            )
            return None, 'apierr'
        if not isinstance(payload, dict):
            return None, 'apierr'

        success = payload.get('success')
        if success is False or str(success).lower() == 'false':
            if proxy_url and is_transient_api_error(payload):
                print('\n   [交易所] 大陆代理返回临时业务错误')
            return None, (
                'transient' if is_transient_api_error(payload) else 'apierr'
            )

        page_help = payload.get('pageHelp')
        if not isinstance(page_help, dict):
            return None, (
                'transient' if is_transient_api_error(payload) else 'apierr'
            )

        items = page_help.get('data', [])
        # 标记为上交所数据
        for item in items:
            item['exchange'] = 'SSE'
        return (items, 'ok') if items else (None, 'nodata')
    except Exception as e:
        remember_network_error('上交所', e)
        return (None, 'neterr') if is_network_error(e) else (None, 'apierr')


def fetch_szse_day(date_str):
    """获取深交所官方基金规模日频数据；仅接受总份额字段。"""
    if not is_weekday(date_str):
        return None, 'nodata'
    try:
        records = fetch_szse_range(date_str, date_str)
    except Exception as e:
        # 深交所对异常/境外出口常直接 reset，逐日打印原始异常会刷屏；
        # 失败原因记入 LAST_NETWORK_ERRORS，由最终的网络诊断块统一输出。
        remember_network_error('深交所', e)
        return (None, 'neterr') if is_network_error(e) else (None, 'apierr')
    if records is None:
        return None, 'neterr'
    items = records.get(date_str, [])
    return (items, 'ok') if items else (None, 'nodata')


def _szse_scale_chunk(start_str, end_str):
    """读取一个不超过六个月的深交所官方份额区间。"""
    url = 'https://www.szse.cn/api/report/ShowReport'
    params = {
        'SHOWTYPE': 'xlsx',
        'CATALOGID': 'scsj_fund_jjgm',
        'TABKEY': 'tab1',
        'txtStart': start_str,
        'txtEnd': end_str,
        'jjlb': 'ETF',
        'random': '0.123456789',
    }
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        'Referer': 'https://www.szse.cn/market/fund/volume/etf/index.html',
        'Accept': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,*/*',
    }
    resp = exchange_request(
        'GET', url, params=params, headers=headers, timeout=45
    )
    if not resp.content:
        return {}
    with warnings.catch_warnings():
        warnings.filterwarnings(
            'ignore',
            message='Workbook contains no default style.*',
            category=UserWarning,
        )
        df = pd.read_excel(BytesIO(resp.content), dtype={'基金代码': str})
    column_map = {str(column).strip(): column for column in df.columns}
    date_column = column_map.get('日期')
    code_column = column_map.get('基金代码')
    share_column = next((
        column_map[name] for name in ('基金份额', '基金规模(份)', '基金规模')
        if name in column_map
    ), None)
    if date_column is None or code_column is None or share_column is None:
        raise ValueError(f'深交所份额表字段异常: {list(df.columns)}')

    result = {}
    for _, row in df.iterrows():
        raw_code = str(row.get(code_column, '')).strip()
        if re.fullmatch(r'\d+\.0+', raw_code):
            raw_code = raw_code.split('.', 1)[0]
        code = raw_code.zfill(6)
        if code not in SZSE_ETF_MAP:
            continue
        date_value = pd.to_datetime(row.get(date_column), errors='coerce')
        share_value = parse_val(row.get(share_column))
        if pd.isna(date_value) or share_value is None:
            continue
        date_key = date_value.strftime('%Y-%m-%d')
        result.setdefault(date_key, []).append({
            'SEC_CODE': code,
            'TOT_VOL': share_value,
            'exchange': 'SZSE',
        })
    return result


def fetch_szse_range(start_str, end_str):
    """分块获取深交所官方日频份额，返回 date -> items。"""
    try:
        start = datetime.strptime(start_str, '%Y-%m-%d')
        end = datetime.strptime(end_str, '%Y-%m-%d')
    except ValueError:
        return None
    if end < start:
        return {}

    all_records = {}
    cursor = start
    while cursor <= end:
        chunk_end = min(cursor + timedelta(days=SZSE_HISTORY_CHUNK_DAYS), end)
        chunk = _szse_scale_chunk(
            cursor.strftime('%Y-%m-%d'),
            chunk_end.strftime('%Y-%m-%d'),
        )
        for date_key, items in chunk.items():
            all_records.setdefault(date_key, []).extend(items)
        print(f'   [深交所] {cursor:%Y-%m-%d} ~ {chunk_end:%Y-%m-%d} '
              f'获取 {len(chunk)} 个交易日')
        cursor = chunk_end + timedelta(days=1)
        time.sleep(0.25)
    return all_records


def refresh_szse_history(results):
    """
    将旧断点中的深交所备用接口/模拟数据替换为官方日频总份额。
    旧数据保留到新数据完整获取成功后才原子替换。
    """
    valid_dates = sorted({
        r['date'] for r in results
        if any(str(item.get('SEC_CODE', '')).strip() in SSE_ETF_MAP
               for item in r.get('items', []))
    })
    if not valid_dates:
        return results

    print(f'▶  修复深交所历史口径：{valid_dates[0]} ~ {valid_dates[-1]}')
    try:
        official = fetch_szse_range(valid_dates[0], valid_dates[-1])
    except Exception as e:
        print(f'  [警告] 深交所官方数据获取失败，保留旧断点: {str(e)[:120]}')
        return results
    if not official:
        print('  [警告] 未获取到深交所官方数据，保留旧断点。')
        return results

    coverage = len(set(official).intersection(valid_dates)) / max(len(valid_dates), 1)
    if coverage < 0.75:
        print(f'  [警告] 官方数据覆盖率仅 {coverage:.1%}，为避免丢失数据保留旧断点。')
        return results

    valid_date_set = set(valid_dates)
    merged = []
    for day in results:
        date_key = day.get('date')
        if date_key not in valid_date_set:
            continue
        sse_items = [
            item for item in day.get('items', [])
            if str(item.get('SEC_CODE', '')).strip() in SSE_ETF_MAP
        ]
        szse_items = official.get(date_key, [])
        if sse_items or szse_items:
            merged.append({'date': date_key, 'items': sse_items + szse_items})

    merged.sort(key=lambda x: x['date'], reverse=True)
    save_checkpoint(merged, note='深交所份额已切换为官方日频口径')
    print(f'✅ 深交所历史修复完成：{len(merged)} 个交易日，覆盖率 {coverage:.1%}')
    return merged


def fetch_combined_day(date_str, szse_records=None):
    """获取双交易所合并数据（仅接受上交所 + 深交所官方日频口径）。

    注意：严禁回退到新浪开放式基金规模快照（ak.fund_scale_open_sina），
    该接口对场内 ETF 返回的是严重滞后的历史/季报份额，但更新日期标为当天，
    一旦入库会造成 60%~80% 的假暴跌与净流入失真。
    """
    LAST_NETWORK_ERRORS.clear()
    sse_items, sse_status = fetch_sse_day(date_str)
    if szse_records is None:
        szse_items, szse_status = fetch_szse_day(date_str)
    else:
        szse_items = szse_records.get(date_str, [])
        szse_status = 'ok' if szse_items else 'nodata'

    if sse_status == 'transient' or szse_status == 'transient':
        return (None, 'transient')
    if sse_status == 'neterr' or szse_status == 'neterr':
        return (None, 'neterr')
    if sse_status == 'apierr' or szse_status == 'apierr':
        return (None, 'apierr')

    # 要求沪深两市当日官方数据同时齐备才落盘，避免写入缺半边交易所的残缺日记录
    if sse_status == 'ok' and szse_status == 'ok' and sse_items and szse_items:
        return (list(sse_items) + list(szse_items), 'ok')
    if sse_status == 'ok' and szse_status == 'nodata':
        print('\n   [深交所] 官方日频数据未发布，跳过写入待下次补齐', end='  ')
    elif szse_status == 'ok' and sse_status == 'nodata':
        print('\n   [上交所] 官方日频数据未发布，跳过写入待下次补齐', end='  ')
    return (None, 'nodata')


def fetch_sina_snapshot():
    """
    获取新浪基金当前总份额快照。

    该接口可用于补充每日最新份额，但不能提供完整历史。
    """
    try:
        frame = ak.fund_scale_open_sina(symbol='股票型基金')
    except Exception as e:
        print(f'   [新浪快照] 获取失败: {str(e)[:200]}')
        return None
    required = {'基金代码', '最近总份额', '更新日期'}
    if not required.issubset(frame.columns):
        print(f'   [新浪快照] 字段异常: {list(frame.columns)}')
        return None

    tracked = set(SSE_ETF_MAP) | set(SZSE_ETF_MAP)
    records = {}
    for _, row in frame.iterrows():
        code = str(row.get('基金代码', '')).strip()
        if code not in tracked:
            continue
        raw_date = row.get('更新日期')
        date_value = pd.to_datetime(raw_date, errors='coerce')
        share_value = parse_val(
            str(row.get('最近总份额', '')).replace(',', '')
        )
        if pd.isna(date_value) or share_value is None:
            continue
        date_key = date_value.strftime('%Y-%m-%d')
        exchange = 'SSE' if code in SSE_ETF_MAP else 'SZSE'
        # 新浪 fund_scale_open_sina「最近总份额」对沪深两市统一为「份」；
        # 断点口径约定 SSE 为「万份」、SZSE 为「份」（见 SHARES_PER_YI），
        # 入库前需把上交所份额除以 10_000 对齐口径，避免 10,000 倍错位。
        tot_vol = (share_value / 10_000.0) if exchange == 'SSE' else share_value
        item = {
            'SEC_CODE': code,
            'TOT_VOL': tot_vol,
            'exchange': exchange,
        }
        bucket = records.setdefault(date_key, {})
        bucket[code] = item

    return {
        date_key: list(items.values()) for date_key, items in records.items()
    }

# ── 4. 通用抓取循环 ─────────────────────────────────────────────────────────

def fetch_dates(date_list, existing_dates, mode_label, is_recent=False):
    """对 date_list 中尚未在 existing_dates 里的日期逐一抓取。"""
    new_records    = []
    stop_reason    = 'completed'
    no_data_dates  = set()
    pending_dates = [
        date_str for date_str in date_list
        if date_str not in existing_dates and is_weekday(date_str)
    ]

    try:
        # 仅采用上交所 / 深交所官方日频份额，不再使用新浪旧份额快照兜底。
        szse_records = None
        if len(pending_dates) > 1:
            try:
                szse_records = fetch_szse_range(min(pending_dates), max(pending_dates))
            except KeyboardInterrupt:
                raise
            except Exception as e:
                print(f'   [深交所] 区间预取失败，回退逐日获取: {str(e)[:100]}')

        for date_str in pending_dates:
            print(f'同步 {date_str} [{mode_label}，已新增 {len(new_records)} 天]', end='  ')
            date_attempt = 0
            skip_to_next_date = False
            while True:
                items, status = fetch_combined_day(
                    date_str,
                    szse_records=szse_records,
                )

                if status == 'ok':
                    new_records.append({'date': date_str, 'items': items})
                    print('✓')
                    break

                if status == 'nodata':
                    no_data_dates.add(date_str)
                    if is_recent:
                        print('— (数据未发布或非交易日)')
                    else:
                        print('— (非交易日)')
                    # 增量检查从旧到新：今天可能还没发布，但不能因此
                    # 跳过今天之前尚未补齐的真实历史缺口。
                    if is_recent and date_str == today_beijing().strftime('%Y-%m-%d'):
                        skip_to_next_date = True
                    break

                if status in ('neterr', 'transient'):
                    date_attempt += 1
                    reason = '网络异常' if status == 'neterr' else '接口临时异常'
                    print(f'\r同步 {date_str} [{mode_label}，已新增 {len(new_records)} 天]  '
                          f'✗ {reason}，重试 {date_attempt}/{MAX_NET_FAILURES}', end='  ')
                    if date_attempt >= MAX_NET_FAILURES:
                        try:
                            active_proxy = read_exchange_proxy()
                            proxy_state = (
                                f'经 {proxy_display_name(active_proxy)}'
                                if active_proxy else '未配置代理，当前为直连'
                            )
                        except ValueError as e:
                            proxy_state = f'代理配置无效: {e}'
                        print(f'\n   [网络诊断] {proxy_state}')
                        for source, error in LAST_NETWORK_ERRORS.items():
                            print(f'   [{source}] {error}')
                        stop_reason = 'network' if status == 'neterr' else 'apierr'
                        break
                    time.sleep(NET_RETRY_WAIT)
                    continue

                stop_reason = 'apierr'
                print('✗ API错误')
                break

            if stop_reason != 'completed':
                break
            if skip_to_next_date:
                continue
            time.sleep(0.8)

    except KeyboardInterrupt:
        stop_reason = 'interrupt'
        print('\n\n⏸  Ctrl+C 捕获')

    return new_records, stop_reason, no_data_dates

# ── 5. 历史下载模式 ────────────────────────────────────────────────────────────

def collect_history():
    """从今天/断点起向过去方向逐日抓取。"""
    results, last_date = load_checkpoint()
    existing_dates     = {r['date'] for r in results}

    if last_date:
        start = datetime.strptime(last_date, '%Y-%m-%d') - timedelta(days=1)
        print(f'▶  历史下载（续传），从 {start.strftime("%Y-%m-%d")} 继续向前')
    else:
        start = today_beijing()
        print(f'▶  历史下载（首次），从今天起向前追溯')

    print(f'   目标 {TARGET_DAYS} 个交易日 | 截止 {CUTOFF_DATE.strftime("%Y-%m-%d")}')
    print('   Ctrl+C 可随时中断并保存进度')
    print('=' * 60)

    # 生成待抓日期列表（倒序）
    date_list = []
    d = start
    while d >= CUTOFF_DATE and (len(existing_dates) + len(date_list)) < TARGET_DAYS:
        if d.weekday() < 5:
            date_list.append(d.strftime('%Y-%m-%d'))
        d -= timedelta(days=1)

    new_records, stop_reason, _ = fetch_dates(date_list, existing_dates, '历史')

    # 合并（批量合并后统一写盘，避免在循环内重复全量序列化 N 次）
    for r in new_records:
        results.append(r)
        existing_dates.add(r['date'])

    completed = (stop_reason == 'completed')

    if stop_reason == 'interrupt':
        save_checkpoint(results, note='Ctrl+C 中断')
        print(f'✅ 已保存 {len(results)} 个交易日 → {CHECKPOINT}')
    elif stop_reason == 'network':
        save_checkpoint(results, note='断网自动保存')
        print(f'🔌 断网，已保存 {len(results)} 个交易日 → {CHECKPOINT}')
    elif completed:
        save_checkpoint(results, note='全量采集完成')
        print(f'✅ 历史数据采集完成，共 {len(results)} 个交易日')
    else:
        save_checkpoint(results, note=f'历史采集中断（{stop_reason}）')
        print(f'⚠  历史采集中断（{stop_reason}），已保存 {len(results)} 个交易日')

    return results, completed

# ── 6. 增量更新模式 ────────────────────────────────────────────────────────────

def incremental_update():
    """增量更新模式"""
    latest_str = read_latest_date()
    if not latest_str:
        print('❌ 无法读取已有最新日期，请检查断点文件。')
        return [], 0, 'network', set()

    latest = datetime.strptime(latest_str, '%Y-%m-%d')
    today  = today_beijing()

    if latest >= today:
        print(f'✅ 数据已是最新（{latest_str}），无需更新。')
        return read_all_results(), 0, 'completed', set()

    # 生成待检查日期（正向）
    date_list, d = [], latest + timedelta(days=1)
    while d <= today:
        if d.weekday() < 5:
            date_list.append(d.strftime('%Y-%m-%d'))
        d += timedelta(days=1)

    if not date_list:
        print('✅ 当前日期之后没有新的工作日，无需更新。')
        return read_all_results(), 0, 'completed', set()

    print(f'▶  增量更新模式')
    print(f'   已有数据最新日期 : {latest_str}')
    print(f'   待检查范围       : {date_list[0]} ~ {date_list[-1]}')
    print('=' * 60)

    existing_results = read_all_results()
    existing_dates   = {r['date'] for r in existing_results}

    new_records, stop_reason, no_data_dates = fetch_dates(
        date_list, existing_dates, '增量', is_recent=True
    )

    # 合并去重
    merged_map = {r['date']: r for r in existing_results}
    for r in new_records:
        merged_map[r['date']] = r
    merged_results = sorted(merged_map.values(), key=lambda x: x['date'], reverse=True)

    new_count = len(new_records)
    if new_count > 0:
        if stop_reason == 'completed':
            note = f'增量更新完成，新增 {new_count} 天'
        else:
            note = f'增量更新中断（{stop_reason}），已新增 {new_count} 天'
        save_checkpoint(merged_results, note=note)
        print(f'\n✅ 新增 {new_count} 个交易日，已合并保存')
    else:
        if stop_reason == 'completed':
            print(f'\n✅ 检查完毕，期间暂无新交易日数据。')
        else:
            print(f'\n⚠  更新中断（{stop_reason}），未获取到新数据。')

    return merged_results, new_count, stop_reason, no_data_dates

# ── 7. 数据整理 ────────────────────────────────────────────────────────────────

def parse_val(v):
    """解析数值，支持多种格式"""
    if v is None:
        return None
    if isinstance(v, float) and pd.isna(v):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        # 移除千分位分隔符和空格
        clean_v = str(v).replace(',', '').replace(' ', '').strip()
        # 处理百分比等特殊格式
        if '%' in clean_v:
            return float(clean_v.replace('%', '')) / 100
        # 处理带单位的数值
        if '万' in clean_v:
            return float(clean_v.replace('万', '')) * 10000
        if '亿' in clean_v:
            return float(clean_v.replace('亿', '')) * 100000000
        return float(clean_v)
    except (ValueError, AttributeError):
        return None


def share_to_yi(value, exchange):
    """将交易所原始份额统一折算为亿份。"""
    parsed = parse_val(value)
    divisor = SHARES_PER_YI.get(exchange)
    if parsed is None or not divisor:
        return None
    return parsed / divisor


def build_plot_data(results, index_prices=None):
    """
    构建 Plotly trace 列表。
    关键：所有 ETF trace 共用同一组 all_dates（按日期升序），
    上证指数 x 也必须与之完全对齐，避免 category 轴错位。
    """
    if not results:
        return []

    # ── 只保留真实交易日；有指数时以指数交易日为准 ───────────────────────────
    candidate_dates = {
        r['date'] for r in results
        if is_weekday(r.get('date', ''))
    }
    if index_prices:
        all_dates = sorted(candidate_dates.intersection(index_prices))
    else:
        all_dates = sorted(candidate_dates)
    if not all_dates:
        return []

    # ── 预建 date→items 索引 ─────────────────────────────────────────────────
    date_to_items = {}
    for r in results:
        date_to_items.setdefault(r['date'], []).extend(r.get('items', []))

    plot_data = []

    # ── 收集每只 ETF 在每个日期的值 ─────────────────────────────────────────
    sse_vals  = {code: {} for code in SSE_ETF_MAP}
    szse_vals = {code: {} for code in SZSE_ETF_MAP}

    for date, items in date_to_items.items():
        for item in items:
            code     = str(item.get('SEC_CODE', item.get('szse_code', ''))).strip()
            exchange = item.get('exchange', 'SSE')
            val      = share_to_yi(
                item.get('TOT_VOL', item.get('szse_share')),
                exchange,
            )
            if code in SSE_ETF_MAP and exchange == 'SSE' and val is not None:
                sse_vals[code][date] = val
            elif code in SZSE_ETF_MAP and exchange == 'SZSE' and val is not None:
                szse_vals[code][date] = val

    # ── 调色板 ───────────────────────────────────────────────────────────────
    sse_palette = ['#2563eb','#0f766e','#7c3aed','#0891b2','#4f46e5',
                   '#0284c7','#059669','#6d28d9','#0369a1']
    szse_palette = ['#d97706','#dc2626','#ea580c','#b45309','#be123c',
                    '#c2410c','#a21caf','#b91c1c','#92400e','#9a3412']

    # ── 上交所 traces ─────────────────────────────────────────────────────────
    for i, (code, name) in enumerate(SSE_ETF_MAP.items()):
        y_vals = [sse_vals[code].get(d, None) for d in all_dates]
        # 跳过完全没有数据的 ETF
        if all(v is None for v in y_vals):
            continue
        plot_data.append({
            'x':            all_dates,
            'y':            y_vals,
            'name':         f'{name}({code})',
            'short_name':   name,
            'code':         code,
            'mode':         'lines',
            'line':         {'width': 1.7, 'color': sse_palette[i % len(sse_palette)]},
            'connectgaps':  True,
            'yaxis':        'y',
            'exchange':     'SSE',
            'hovertemplate': f'<b>{name}({code})</b><br>%{{x}}<br>总份额: <b>%{{y:,.2f}}</b> 亿份<extra></extra>',
        })

    # ── 深交所 traces ─────────────────────────────────────────────────────────
    for i, (code, name) in enumerate(SZSE_ETF_MAP.items()):
        y_vals = [szse_vals[code].get(d, None) for d in all_dates]
        if all(v is None for v in y_vals):
            continue
        plot_data.append({
            'x':            all_dates,
            'y':            y_vals,
            'name':         f'{name}({code})',
            'short_name':   name,
            'code':         code,
            'mode':         'lines',
            'line':         {'width': 1.7, 'color': szse_palette[i % len(szse_palette)], 'dash': 'dot'},
            'connectgaps':  True,
            'yaxis':        'y',
            'exchange':     'SZSE',
            'hovertemplate': f'<b>{name}({code})</b><br>%{{x}}<br>总份额: <b>%{{y:,.2f}}</b> 亿份<extra></extra>',
        })

    # ── 上证指数（最后一条，右轴，x 完全对齐） ───────────────────────────────
    if index_prices and plot_data:
        idx_y = [index_prices.get(d, None) for d in all_dates]
        plot_data.append({
            'x':            all_dates,
            'y':            idx_y,
            'name':         '上证指数(000001)',
            'short_name':   '上证指数',
            'code':         '000001',
            'trace_kind':   'index',
            'mode':         'lines',
            'line':         {'width': 2.2, 'color': '#f85149'},
            'connectgaps':  True,
            'yaxis':        'y2',
            'hovertemplate': '<b>上证指数</b><br>%{x}<br>收盘: <b>%{y:,.2f}</b> 点<extra></extra>',
        })

    return plot_data


# ── 7.5 行情 / 主动净买入 / 汇金持仓（三个外部源，全部带本地缓存） ────────────────
#
# 交易所接口只给「总份额」，明细表还要规模、成交额、涨跌、主动净买入、汇金持仓：
#   · 日 K（收盘 / 涨跌 / 成交额）→ 东方财富 push2his
#   · 主动净买入 → 腾讯行情 qt.gtimg.cn 的外盘/内盘（逐笔主动买卖推算，非资金流向）
#   · 汇金持仓 → 证券之星十大持有人页（2025 年报口径）
# 三者都写本地缓存并随仓库提交：任一源临时不可用时沿用上次结果，不让整张表变空。

QUOTE_CACHE  = os.path.join('data', 'etf_quotes.json')
FLOW_CACHE   = os.path.join('data', 'etf_flow.json')
HUIJIN_CACHE = os.path.join('data', 'etf_huijin.json')
CRYPTO_CACHE = os.path.join('data', 'crypto_flow.json')
KZGFLOW_URL  = 'https://www.kzgflow.com/data.js'   # BTC/ETH 现货 ETF 日度净流量（Farside 口径）
QUOTE_LOOKBACK_DAYS = 1500         # 日 K 回看（自然人日）：要覆盖 TREND_START_DATE 起的长区间图
FLOW_KEEP_DAYS      = 90           # 主动净买入只保留最近 90 个自然日
QUOTE_KEEP_DAYS     = 1000         # 日 K 保留约 4 年（日度成交额/净流入图要从 2023 起画）
TREND_START_DATE    = '2023-01-01'  # 长区间图的起点（用户要求「2023 之后」）


def _load_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default


def _save_json(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(tmp, path)


def _secid(code):
    """东财 secid：沪市 1.xxxxxx，深市 0.xxxxxx。"""
    return ('1.' if str(code)[0] in '56' else '0.') + str(code)


def _tencent_kline(code, count=160):
    """腾讯日 K 兜底：返回 [(date, close, pct, amount_yi)]。

    东财 push2his 会按出口 IP 突发限流（连续 20 次以后常见 RemoteDisconnected），
    此时退到腾讯：它给 OHLC + 成交量（手）。成交额按「量 × 四价均值」估算 ——
    只用收盘价会在单边行情里系统性偏低（实测 12-04 大跌日 159915 低估 2.7%），
    换成开高低收四价均值后误差压到 0.5% 以内。
    当日成交额不用估算：由 _tencent_quote 的真实字段覆盖，见 fetch_etf_quotes。
    """
    sym = ('sh' if str(code)[0] in '56' else 'sz') + str(code)
    url = f'https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,{count},'
    resp = HTTP_SESSION.get(url, headers={'User-Agent': HEADERS['User-Agent']}, timeout=12)
    resp.raise_for_status()
    data = (resp.json() or {}).get('data') or {}
    rows = (data.get(sym) or {}).get('day') or []
    out, prev = [], None
    for item in rows:
        if len(item) < 6:
            continue
        try:
            op, close = float(item[1]), float(item[2])
            hi, lo = float(item[3]), float(item[4])
            volume = float(item[5])
        except (ValueError, TypeError):
            continue
        pct = ((close / prev - 1) * 100) if prev else 0.0
        px = [p for p in (op, close, hi, lo) if p > 0]
        avg = sum(px) / len(px) if px else close
        out.append((item[0], round(close, 4), round(pct, 2), round(volume * 100 * avg / 1e8, 4)))
        prev = close
    return out


def fetch_etf_quotes(codes=None):
    """抓取 ETF 日 K（收盘价 / 涨跌幅 / 成交额），返回 {code: {date: [close, pct, amount_yi]}}。

    单只一次请求即可拿满回看窗口，20 只约 10 秒；失败时回退到本地缓存。
    """
    codes = list(codes or ETF_META)
    cache = _load_json(QUOTE_CACHE, {})
    store = cache.get('data') or {}
    beg = (datetime.now() - timedelta(days=QUOTE_LOOKBACK_DAYS)).strftime('%Y%m%d')
    # 日度成交额/净流入图从 TREND_START_DATE 起画，回看窗口至少要覆盖到那天
    beg = min(beg, TREND_START_DATE.replace('-', ''))
    headers = {
        'User-Agent': HEADERS['User-Agent'],
        'Referer': 'https://quote.eastmoney.com/',
        'Accept': '*/*',
    }
    ok = fail = fallback = 0
    # 东财不可用时才去取腾讯实时快照（批量一次，20 只共用），用来校正当日成交额
    spot_holder = {}
    for code in codes:
        url = (
            'https://push2his.eastmoney.com/api/qt/stock/kline/get'
            f'?secid={_secid(code)}'
            '&fields1=f1,f2,f3,f4,f5,f6'
            '&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61'
            f'&klt=101&fqt=0&beg={beg}&end=20500101&lmt=1000'
        )
        klines = []
        for attempt in range(2):
            try:
                resp = HTTP_SESSION.get(url, headers=headers, timeout=15)
                resp.raise_for_status()
                klines = ((resp.json() or {}).get('data') or {}).get('klines') or []
                if klines:
                    break
            except Exception:
                time.sleep(0.8)
        if klines:
            rows = store.setdefault(code, {})
            for line in klines:
                cols = line.split(',')
                if len(cols) < 9:
                    continue
                try:
                    rows[cols[0]] = [
                        round(float(cols[2]), 4),          # 收盘价
                        round(float(cols[8]), 2),          # 涨跌幅 %
                        round(float(cols[6]) / 1e8, 4),    # 成交额（亿元）
                    ]
                except (ValueError, IndexError):
                    continue
            ok += 1
        else:
            # 东财不可用：用腾讯日 K 补「缓存里还没有的日期」，已有数据不覆盖
            try:
                rows = store.setdefault(code, {})
                # count 给满 1000 根：长区间图要从 2023 起画，只取 160 根不够
                kl = _tencent_kline(code, count=1000)
                last_d = kl[-1][0] if kl else None
                # 当日成交额取腾讯实时接口的真实字段：量 × 均价只是估算，
                # 12-04 单边下跌日实测 159915 低估 2.7%（185.06 vs 190.24）
                if not spot_holder.get('done'):
                    spot_holder['done'] = True
                    try:
                        spot_holder['data'] = _tencent_quote(codes)
                    except Exception:
                        spot_holder['data'] = {}
                s = (spot_holder.get('data') or {}).get(code) or {}
                # 只认日期对得上的快照，盘前跑时腾讯可能还停在上一交易日
                real = s.get('amount_yi') if (s.get('date') and s.get('date') == last_d) else None
                touched = 0
                for d, close, pct, amount in kl:
                    if last_d and d == last_d and real:
                        amount = real
                    if d not in rows:
                        rows[d] = [close, pct, amount]
                        touched += 1
                    elif last_d and d == last_d and real:
                        # 缓存里当天可能是早前估算写进去的，与真实成交额不等就纠正
                        old = rows[d][2] if len(rows[d]) > 2 else None
                        if old is None or abs(old - amount) > 1e-6:
                            rows[d] = [close, pct, amount]
                            touched += 1
                if touched:
                    fallback += 1
                else:
                    fail += 1
            except Exception as e:
                fail += 1
                print(f'   [行情] {code} 日 K 获取失败，沿用缓存: {str(e)[:70]}')
        time.sleep(0.15)
    # 东财全灭但腾讯兜底成功时也要落盘：否则每次跑都从旧缓存重抓，
    # 当日真实成交额永远写不进去（12-04 实测踩到）
    if ok or fallback:
        # 只留最近 QUOTE_KEEP_DAYS 个交易日：20 日均额要 21 天、sparkline 要 30 天，
        # 再多的历史对页面没用，却会让仓库每天多背 200KB
        store = {
            c: dict(sorted(v.items())[-QUOTE_KEEP_DAYS:])
            for c, v in store.items() if c in ETF_META
        }
        _save_json(QUOTE_CACHE, {
            'saved_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'data': store,
        })
    print(f'   行情日 K：东财 {ok} 只 / 腾讯兜底 {fallback} 只 / 失败 {fail} 只')
    return store


def _tencent_quote(codes):
    """腾讯行情批量快照，返回 {code: {...}}。"""
    symbols = ','.join(('sh' if c[0] in '56' else 'sz') + c for c in codes)
    url = f'https://qt.gtimg.cn/q={symbols}'
    resp = HTTP_SESSION.get(url, headers={'User-Agent': HEADERS['User-Agent']}, timeout=12)
    resp.encoding = 'gbk'
    out = {}
    for chunk in resp.text.split(';'):
        if '~' not in chunk:
            continue
        body = chunk.split('="', 1)[-1].strip().strip('"')
        arr = body.split('~')
        if len(arr) < 46:
            continue
        code = arr[2].strip()
        if code not in codes:
            continue

        def num(i):
            try:
                return float(arr[i])
            except (ValueError, IndexError):
                return 0.0

        outer, inner = num(7), num(8)
        amount_yi = num(37) / 1e4
        ts = (arr[30] or '').strip()
        qdate = f'{ts[0:4]}-{ts[4:6]}-{ts[6:8]}' if (len(ts) >= 8 and ts[:8].isdigit()) else None
        out[code] = {
            'price': num(3),
            'pct': num(32),
            'amount_yi': round(amount_yi, 4),
            'outer': outer,
            'inner': inner,
            # 快照自带日期：凌晨跑 CI 时腾讯返回的是上一交易日收盘，不能用 today 当日期
            'date': qdate,
            # 主动净买入 = (外盘 − 内盘) ÷ (外盘 + 内盘) × 成交额
            'net_yi': round((outer - inner) / (outer + inner) * amount_yi, 4) if (outer + inner) > 0 else 0.0,
            'mktcap_yi': round(num(45), 2),
        }
    return out


def fetch_etf_flow(quote_date=None):
    """抓取当日主动净买入估算并按日缓存，返回 (date, {code: net_yi})。"""
    cache = _load_json(FLOW_CACHE, {})
    data = cache.get('data') or {}
    codes = list(ETF_META)
    try:
        snap = _tencent_quote(codes)
    except Exception as e:
        print(f'   [主动净买入] 腾讯行情不可用，沿用缓存: {str(e)[:80]}')
        snap = {}
    if snap:
        # 日期以行情快照自带的时间戳为准：凌晨/周末跑时 today 会晚一天，
        # 直接把上一交易日的净买入记到当天，会让「主动净买入」与成交额不同日
        snap_days = [v.get('date') for v in snap.values() if v.get('date')]
        day_key = quote_date or (max(snap_days) if snap_days else None) or today_str()
        bucket = data.setdefault(day_key, {})
        for code, item in snap.items():
            bucket[code] = item.get('net_yi', 0.0)
        # 只保留最近 FLOW_KEEP_DAYS 天
        cutoff = (datetime.now() - timedelta(days=FLOW_KEEP_DAYS)).strftime('%Y-%m-%d')
        data = {d: v for d, v in data.items() if d >= cutoff}
        _save_json(FLOW_CACHE, {
            'saved_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'data': data,
        })
        print(f'   主动净买入：{day_key} 命中 {len(bucket)} 只')
    days = sorted(data)
    if not days:
        return None, {}
    latest = days[-1]
    return latest, data.get(latest, {})


def fetch_huijin_holdings(cache_ttl_days=30):
    """从证券之星十大持有人页汇总「汇金系」持有份额（亿份），返回 (报告期, {code: 亿份})。"""
    cached = _load_json(HUIJIN_CACHE, {})
    out = dict(cached.get('data') or {})
    period = cached.get('period') or ''
    saved_at_str = cached.get('saved_at') or ''
    if out and saved_at_str and cache_ttl_days > 0:
        try:
            saved_dt = datetime.strptime(saved_at_str, '%Y-%m-%d %H:%M:%S')
            age_days = (datetime.now() - saved_dt).total_seconds() / 86400.0
            if 0 <= age_days < cache_ttl_days:
                print(f'   汇金持仓（{period or "缓存"}）：命中缓存（{int(age_days)} 天前，TTL {cache_ttl_days} 天），跳过远程请求')
                return period, out
        except ValueError:
            pass
    headers = {'User-Agent': HEADERS['User-Agent']}
    fetched = 0
    for code in ETF_META:
        url = f'https://fund.stockstar.com/funds/f10/fundholder_{code}.html'
        try:
            resp = HTTP_SESSION.get(url, headers=headers, timeout=15)
            resp.raise_for_status()
            html_text = resp.content.decode('gbk', errors='ignore')
        except Exception as e:
            print(f'   [汇金持仓] {code} 获取失败，沿用缓存: {str(e)[:70]}')
            continue
        m_period = re.search(r'截止日[:：]\s*(\d{4}-\d{2}-\d{2})', html_text)
        if m_period and not period:
            period = m_period.group(1)
        total = 0.0
        hit = False
        for tr in re.findall(r'<tr[^>]*>(.*?)</tr>', html_text, re.S):
            cells = [
                re.sub(r'<[^>]+>', '', c).replace('&nbsp;', ' ').strip()
                for c in re.findall(r'<td[^>]*>(.*?)</td>', tr, re.S)
            ]
            if len(cells) < 3 or '汇金' not in cells[1]:
                continue
            try:
                total += float(cells[2].replace(',', ''))
                hit = True
            except ValueError:
                continue
        if hit:
            out[code] = round(total / 1e8, 2)
            fetched += 1
        time.sleep(0.05)
    if fetched:
        _save_json(HUIJIN_CACHE, {
            'period': period,
            'saved_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'data': out,
        })
    print(f'   汇金持仓（{period or "缓存"}）：命中 {len(out)} 只 / 本次更新 {fetched} 只')
    return period, out


def _extract_site_data(text):
    """从 kzgflow 的 data.js 里取出 window.SITE_DATA = {...} 的 JSON 部分。"""
    i = text.index('window.SITE_DATA')
    i = text.index('{', i)
    depth, j, in_str, esc = 0, i, False, False
    while j < len(text):
        ch = text[j]
        if in_str:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    return json.loads(text[i:j + 1])
        j += 1
    raise ValueError('SITE_DATA 括号不闭合')


_FARSIDE_URLS = {
    'btc': 'https://farside.co.uk/bitcoin-etf-flow-all-data/',
    'eth': 'https://farside.co.uk/ethereum-etf-flow-all-data/',
}
_FARSIDE_DATE_RE = re.compile(r'^\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{4}$')


def _parse_farside_num(text):
    """解析 Farside 表格数值：'(121.4)' -> -121.4，'1,234.5' -> 1234.5，'-' -> None。"""
    s = str(text or '').strip().replace(',', '')
    if not s or s in ('-', '—', '–'):
        return None
    neg = False
    if s.startswith('(') and s.endswith(')'):
        neg = True
        s = s[1:-1].strip()
    try:
        val = float(s)
        return -val if neg else val
    except ValueError:
        return None


def _fetch_farside_flows(key):
    """直连 Farside Investors 官方页解析日度净流量（百万美元），返回 ([[YYYY-MM-DD, float], ...], tickers)。

    注意：Farside 页面部分 <tr> 存在未闭合标签，直接按扁平 <td> 流扫描日期单元格 + 固定列宽定位 Total，
    比依赖 DOM 层级更稳健。
    """
    url = _FARSIDE_URLS.get(key)
    if not url:
        return [], []
    resp = HTTP_SESSION.get(url, headers={
        'User-Agent': HEADERS['User-Agent'],
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    }, timeout=20)
    resp.raise_for_status()
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(resp.text, 'html.parser')

    best_flows = []
    best_tickers = []
    for table in soup.find_all('table'):
        # 找包含 'Total' 的表头行确定列数与 ticker 列表
        ncols = 0
        tickers = []
        for tr in table.find_all('tr')[:4]:
            cells = [c.get_text(' ', strip=True) for c in tr.find_all(['th', 'td'], recursive=False)]
            if cells and cells[-1].lower() == 'total' and len(cells) >= 4:
                ncols = len(cells)
                tickers = [x for x in cells[1:-1] if x]
                break
        if not ncols:
            continue
        # 扁平扫描表格内所有 <td>，匹配日期单元格并按列宽取对应的 Total 列
        tds = [td.get_text(' ', strip=True) for td in table.find_all('td')]
        flows = []
        i = 0
        n = len(tds)
        while i + ncols <= n:
            cell = tds[i]
            if _FARSIDE_DATE_RE.match(cell):
                try:
                    dt = datetime.strptime(cell, '%d %b %Y').strftime('%Y-%m-%d')
                except ValueError:
                    i += 1
                    continue
                total_val = _parse_farside_num(tds[i + ncols - 1])
                if total_val is not None:
                    flows.append([dt, round(total_val, 4)])
                i += ncols
            else:
                i += 1
        if len(flows) > len(best_flows):
            best_flows = flows
            best_tickers = tickers
    return best_flows, best_tickers


def fetch_crypto_flows():
    """抓 BTC / ETH 现货 ETF 的日度净流量（单位：百万美元，Farside Investors 口径）。

    双源策略：
      1. 优先直连 Farside Investors 官方原站（实时性最高，避免第三方中转站停更/滞后）；
      2. 同步拉取 kzgflow.com/data.js 补充 AUM / 持仓量等元数据，并在 Farside 不可用时兜底；
      3. 与本地缓存按日期并集合并，单源失败不丢历史数据。
    """
    cache = _load_json(CRYPTO_CACHE, {}) or {}
    old = cache.get('data') or {}

    site = {}
    try:
        resp = HTTP_SESSION.get(KZGFLOW_URL, headers={
            'User-Agent': HEADERS['User-Agent'],
            'Referer': 'https://www.kzgflow.com/',
        }, timeout=20)
        resp.raise_for_status()
        site = _extract_site_data(resp.text)
    except Exception as e:
        print(f'   [加密] kzgflow 元数据抓取失败（不影响 Farside 直连）: {str(e)[:80]}')

    farside_data = {}
    for key in ('btc', 'eth'):
        try:
            f_flows, f_tickers = _fetch_farside_flows(key)
            if f_flows:
                farside_data[key] = (f_flows, f_tickers)
        except Exception as e:
            print(f'   [加密] Farside {key.upper()} 直连失败，将回退 kzgflow/缓存: {str(e)[:80]}')

    if not site and not farside_data:
        print(f'   [加密] 双源均失败，沿用缓存（{len(old)} 个资产）')
        return old

    stats = site.get('stats') or {}
    sources = site.get('flow_sources') or {}
    by_asset = site.get('as_of_by_asset') or {}
    now_iso = datetime.now(BEIJING_TZ).strftime('%Y-%m-%dT%H:%M:%S+08:00')
    out = {}
    for key in ('btc', 'eth'):
        prev_node = old.get(key) or {}
        prev = prev_node.get('flows') or []
        kzg_fresh = site.get(f'{key}_flows') or []
        fs_flows, fs_tickers = farside_data.get(key, ([], []))

        merged = {}
        for d, v in prev:
            try:
                merged[str(d)] = float(v)
            except (TypeError, ValueError):
                continue
        before_dates = set(merged.keys())

        # 先合 kzgflow，再用 Farside 官方直连覆盖（官方原站优先级最高）
        for source_rows in (kzg_fresh, fs_flows):
            for row in source_rows:
                if not row or len(row) < 2:
                    continue
                try:
                    d, v = str(row[0]), float(row[1])
                except (TypeError, ValueError):
                    continue
                merged[d] = v

        if not merged:
            continue
        flows = [[d, round(merged[d], 4)] for d in sorted(merged)]
        added = len(set(merged.keys()) - before_dates)
        src = sources.get(key) or {}
        latest_date = flows[-1][0]
        src_tag = 'Farside 直连' if fs_flows else 'kzgflow 镜像'
        out[key] = {
            'flows': flows,
            'as_of': latest_date,
            'tickers': fs_tickers or src.get('tickers') or prev_node.get('tickers') or [],
            'provider': 'Farside Investors',
            'retrieved_at': now_iso if fs_flows else (src.get('retrieved_at') or prev_node.get('retrieved_at') or ''),
            'launch': stats.get(f'{key}_launch') or prev_node.get('launch') or '',
            'aum_musd': stats.get(f'{key}_aum_musd') if stats.get(f'{key}_aum_musd') is not None else prev_node.get('aum_musd'),
            'holdings': stats.get('btc_holdings_btc') if key == 'btc' and stats.get('btc_holdings_btc') is not None else prev_node.get('holdings'),
        }
        print(f'   加密 {key.upper()} 净流量：{len(flows)} 个交易日（新增 {added}，{src_tag}）至 {latest_date}')

    if not out:
        return old
    _save_json(CRYPTO_CACHE, {
        'saved_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'data': out,
    })
    return out


def build_trend(results, quotes, index_prices, start=TREND_START_DATE):
    """池内 20 只 ETF 的日度合计成交额 / 申赎净流入，配上证综指（2023 年起）。

    和 `shares` 只给最近 max_dates 天不同，这里只输出三条聚合序列，
    几年下来也只有几十 KB，够画「2023 之后」的长区间图。

    净流入口径 = Σ(当日份额 − 上一可得份额) × 当日收盘价（亿份 × 元 = 亿元），
    即申赎带来的资金净流入估算，不含二级市场买卖。
    """
    quotes = quotes or {}
    index_prices = index_prices or {}

    # 份额矩阵：全历史，不受 build_snapshot 的 max_dates 截断
    shares = {}
    for r in results:
        d = r.get('date', '')
        if d < start or not is_weekday(d):
            continue
        row = {}
        for item in r.get('items', []):
            code = str(item.get('SEC_CODE', '')).strip()
            if code not in ETF_META:
                continue
            v = share_to_yi(item.get('TOT_VOL'), item.get('exchange', 'SSE'))
            if v is not None:
                row[code] = v
        if row:
            shares[d] = row

    dates = sorted(set(shares) | {d for c in quotes
                                  for d in quotes.get(c, {}) if d >= start})
    if not dates:
        return {'start': start, 'dates': [], 'amt': [], 'net': [], 'idx': []}

    amt_out, net_out, idx_out = [], [], []
    prev_shares = {}
    for d in dates:
        amt, has_amt = 0.0, False
        for code in ETF_META:
            row = (quotes.get(code) or {}).get(d)
            if row and len(row) > 2 and row[2]:
                amt += row[2]
                has_amt = True

        net, has_net = 0.0, False
        day_shares = shares.get(d) or {}
        for code in ETF_META:
            cur = day_shares.get(code)
            if cur is None:
                continue
            base = prev_shares.get(code)
            if base is not None:
                row = (quotes.get(code) or {}).get(d)
                if row and row[0]:
                    net += (cur - base) * row[0]
                    has_net = True
            prev_shares[code] = cur

        amt_out.append(round(amt, 1) if has_amt else None)
        net_out.append(round(net, 2) if has_net else None)
        idx_out.append(round(index_prices[d], 2) if d in index_prices else None)

    return {'start': start, 'dates': dates, 'amt': amt_out, 'net': net_out, 'idx': idx_out}


def build_snapshot(results, index_prices=None, quotes=None, flow=None,
                   flow_date=None, huijin=None, huijin_period='', max_dates=None,
                   crypto=None):
    """把份额断点 + 行情 + 主动净买入 + 汇金持仓拼成前端要的单一快照。

    返回结构（直接 JSON 内嵌进页面）：
      dates   份额日期轴（升序，起点与长区间图一致：TREND_START_DATE 之后）
      shares  {date: {code: 亿份}}
      index   {date: 上证指数收盘}
      items   20 只标的的当日指标（表 + 复盘卡都从这里取）
    """
    if not results:
        return {'dates': [], 'shares': {}, 'index': {}, 'items': [],
                'trade_date': '', 'shares_date': '', 'generated_at': '',
                'huijin_period': huijin_period, 'flow_date': None, 'flow_ok': False,
                'verdict': {}, 'crypto': crypto or {},
                'trend': {'start': TREND_START_DATE, 'dates': [], 'amt': [], 'net': [], 'idx': []}}

    quotes = quotes or {}
    huijin = huijin or {}
    flow = flow or {}

    # ── 份额矩阵 ─────────────────────────────────────────────────────────────
    # 日期轴以「有份额的交易日」为准，不再与指数日期取交集：
    # 指数源（搜狐）常比交易所份额晚一天，取交集会把最新一天的份额丢掉。
    # 前端按日期查表，指数缺哪一天该点就是 null，不需要对齐长度。
    raw_dates = sorted({
        r['date'] for r in results
        if is_weekday(r.get('date', ''))
    })
    # 起始时间与上方「日度成交额 / 净流入」长区间图对齐到同一天（TREND_START_DATE），
    # 否则份额走势会从 2022 年画起、而净流入从 2023 年起，两张图横轴对不上。
    raw_dates = [d for d in raw_dates if d >= TREND_START_DATE]
    dates = raw_dates[-max_dates:] if max_dates else raw_dates

    shares = {}
    for r in results:
        if r['date'] not in dates:
            continue
        row = shares.setdefault(r['date'], {})
        for item in r.get('items', []):
            code = str(item.get('SEC_CODE', '')).strip()
            if code not in ETF_META:
                continue
            val = share_to_yi(item.get('TOT_VOL'), item.get('exchange', 'SSE'))
            if val is not None:
                row[code] = round(val, 4)
    # 去掉完全没有份额的日期（例如只有指数的空壳）
    dates = [d for d in dates if shares.get(d)]
    shares = {d: shares[d] for d in dates}
    shares_date = dates[-1] if dates else ''

    # ── 行情：取最新报价日 ────────────────────────────────────────────────────
    quote_dates = sorted({d for c in quotes for d in quotes.get(c, {})})
    trade_date = quote_dates[-1] if quote_dates else shares_date

    # 主动净买入必须与成交额同日。fetch_etf_flow 返回的是「最新一天」，
    # 若与 trade_date 不一致（例如凌晨跑出来的隔日键），按日期回查缓存，查不到就留空，
    # 宁可不显示也不能把别的日子的买卖方向贴到今天
    if flow_date and trade_date and flow_date != trade_date:
        cached = (_load_json(FLOW_CACHE, {}) or {}).get('data') or {}
        alt = cached.get(trade_date)
        if alt:
            flow, flow_date = alt, trade_date
        else:
            flow, flow_date = {}, None

    items = []
    for code, name, index_name, market in ETF_UNIVERSE:
        q = quotes.get(code, {})
        row_today = q.get(trade_date) or []
        close = row_today[0] if len(row_today) > 0 else None
        pct = row_today[1] if len(row_today) > 1 else None
        amount = row_today[2] if len(row_today) > 2 else None

        # 20 日均额：取 trade_date 之前 20 个有报价的交易日
        prev_dates = [d for d in quote_dates if d < trade_date][-20:]
        prev_amounts = [q[d][2] for d in prev_dates if len(q.get(d, [])) > 2]
        avg20 = sum(prev_amounts) / len(prev_amounts) if prev_amounts else None
        ratio = (amount / avg20) if (amount and avg20) else None

        # 份额：优先取与该标的有关的最新一天
        series = [(d, shares[d][code]) for d in dates if code in shares.get(d, {})]
        shares_yi = series[-1][1] if series else None
        prev_shares = series[-2][1] if len(series) > 1 else None
        delta = (shares_yi - prev_shares) if (shares_yi is not None and prev_shares is not None) else None

        hist30 = [q[d][2] for d in quote_dates[-30:] if len(q.get(d, [])) > 2]

        items.append({
            'code': code,
            'name': name,
            'index': index_name,
            'market': market,
            'price': close,
            'pct': pct,
            'amount': amount,
            'avg20': round(avg20, 4) if avg20 else None,
            'ratio': round(ratio, 4) if ratio else None,
            'shares': shares_yi,
            'shares_prev': prev_shares,
            'delta': round(delta, 4) if delta is not None else None,
            'subscr': round(delta * close, 4) if (delta is not None and close) else None,
            'mktcap': round(shares_yi * close, 4) if (shares_yi is not None and close) else None,
            'huijin': huijin.get(code),
            'net': flow.get(code),
            'hist': [round(v, 2) for v in hist30],
        })

    # ── 复盘结论：池内加权，仅用有数据的标的 ─────────────────────────────────
    amt_i = [i for i in items if i['amount']]
    sum_amt = sum(i['amount'] for i in amt_i)
    sum_base = sum(i['avg20'] for i in amt_i if i['avg20'])
    ratio_pool = (sum_amt / sum_base) if sum_base else 0

    net_i = [i for i in items if i['net'] is not None]
    sum_net = sum(i['net'] for i in net_i) if net_i else None

    cap_i = [i for i in items if i['mktcap'] and i['pct'] is not None]
    cap_w = sum(i['mktcap'] for i in cap_i)
    wpct = (sum(i['pct'] * i['mktcap'] for i in cap_i) / cap_w) if cap_w else None

    delta_i = [i for i in items if i['delta'] is not None]
    sum_delta = sum(i['delta'] for i in delta_i) if delta_i else None
    sum_subscr = sum(i['subscr'] for i in delta_i if i['subscr'] is not None) if delta_i else None

    if ratio_pool >= 1.8 and (sum_net or 0) > 0:
        level, title = 'hot', '大概率上班了'
    elif ratio_pool >= 1.3 and (sum_net or 0) > 0:
        level, title = 'mid', '有护盘迹象'
    elif ratio_pool >= 1.8:
        level, title = 'mid', '放量了，方向不对'
    elif ratio_pool >= 1.3:
        level, title = 'mid', '成交活跃，证据不够'
    else:
        level, title = 'cool', '没看出上班迹象'

    if sum_net is None:
        reason = (f'池内 {len(amt_i)} 只有效标的合计成交 {sum_amt:,.1f} 亿元，'
                  f'为 20 日均额的 {ratio_pool:.2f} 倍；主动净买入数据本次未取到，方向无从判断。')
    elif level == 'hot':
        reason = (f'池内成交额放大到 20 日均额的 {ratio_pool:.2f} 倍，主动净买入 {sum_net:+,.1f} 亿元。'
                  '放量与净买入同向，是典型的护盘量价特征。')
    elif level == 'mid' and (sum_net or 0) > 0:
        reason = (f'成交额放大到 20 日均额的 {ratio_pool:.2f} 倍，主动净买入 {sum_net:+,.1f} 亿元，'
                  '方向偏买但力度还不够构成强信号。')
    elif level == 'mid' and sum_net <= 0:
        reason = (f'成交额放大到 20 日均额的 {ratio_pool:.2f} 倍，但主动净买入 {sum_net:+,.1f} 亿元，'
                  '大额成交未必是买盘，更像换手或出货。')
    else:
        reason = (f'成交额只有 20 日均额的 {ratio_pool:.2f} 倍，主动净买入 {sum_net:+,.1f} 亿元，量价都平静。')

    if wpct is not None and wpct < -0.5 and level in ('hot', 'mid'):
        reason += f' 池内规模加权涨跌 {wpct:.2f}%，下跌日放量更符合护盘场景。'
    if sum_delta:
        reason += f' 份额合计 {sum_delta:+,.1f} 亿份（{shares_date}），对应市值约 {sum_subscr:+,.1f} 亿元。'

    verdict = {
        'level': level, 'title': title, 'reason': reason,
        'sum_amt': round(sum_amt, 2), 'sum_base': round(sum_base, 2),
        'ratio': round(ratio_pool, 3), 'sum_net': round(sum_net, 2) if sum_net is not None else None,
        'wpct': round(wpct, 3) if wpct is not None else None,
        'sum_delta': round(sum_delta, 2) if sum_delta is not None else None,
        'sum_subscr': round(sum_subscr, 2) if sum_subscr is not None else None,
        'count': len(amt_i), 'flow_ok': bool(net_i),
    }

    return {
        'dates': dates,
        'shares': shares,
        'index': {d: index_prices[d] for d in dates if index_prices and d in index_prices},
        'items': items,
        'trade_date': trade_date,
        'shares_date': shares_date,
        'date_from': dates[0] if dates else '',
        'generated_at': datetime.now(BEIJING_TZ).strftime('%Y-%m-%d %H:%M'),
        'huijin_period': huijin_period,
        'flow_date': flow_date,
        'verdict': verdict,
        'crypto': crypto or {},
        'trend': build_trend(results, quotes, index_prices),
    }


# ── 8. 上证指数数据抓取 ────────────────────────────────────────────────────────────

def fetch_shindex():
    """获取上证指数数据"""
    try:
        resp = requests.get(SHINDEX_SOHU_URL, headers=SHINDEX_HEADERS,
                            timeout=20, proxies={'http': None, 'https': None})
        resp.raise_for_status()
        text = resp.text.strip()
        m    = re.search(r'historySearchHandler\((.+)\)\s*;?\s*$', text, re.DOTALL)
        if not m:
            return {}
        payload = json.loads(m.group(1))
        hq = payload[0].get('hq', [])
        result = {}
        for row in hq:
            if len(row) >= 3:
                date_str = row[0]
                try:
                    close = float(str(row[2]).replace(',', ''))
                    result[date_str] = close
                except (ValueError, TypeError):
                    pass
        return result
    except Exception:
        return {}


def get_shindex_data():
    """智能获取上证指数数据"""
    cached = {}
    if os.path.exists(SHINDEX_CHECKPOINT):
        try:
            with open(SHINDEX_CHECKPOINT, 'r', encoding='utf-8') as f:
                data = json.load(f)
            cached = data.get('prices', {})
        except Exception:
            pass

    today  = today_str()
    latest = max(cached) if cached else None

    if latest and latest >= today:
        return cached

    fresh = fetch_shindex()
    if fresh:
        # 只有出现比缓存更新的日期时才重写，避免每天无数据也改动 saved_at 造成无意义提交
        newest_fresh = max(fresh)
        if latest is None or newest_fresh > latest:
            cached.update(fresh)
            tmp = SHINDEX_CHECKPOINT + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump({
                    'count':    len(cached),
                    'latest':   max(cached),
                    'earliest': min(cached),
                    'saved_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                    'prices':   cached,
                }, f, ensure_ascii=False)
            os.replace(tmp, SHINDEX_CHECKPOINT)
        return cached
    else:
        return cached

# ── 9. Excel 导出 ──────────────────────────────────────────────────────────────

def generate_excel(plot_data, output_path, index_prices=None):
    wb = Workbook()

    # 按交易所分组数据
    sse_data = {}
    szse_data = {}

    for trace in plot_data:
        if '上证指数' in trace['name']:
            continue

        exchange = trace.get('exchange', 'SSE')
        if exchange == 'SSE':
            sse_data[trace['name']] = dict(zip(trace['x'], trace['y']))
        else:
            szse_data[trace['name']] = dict(zip(trace['x'], trace['y']))

    # Sheet1: 上交所ETF数据
    ws1 = wb.active
    ws1.title = '上交所ETF'
    date_sets = [set(d.keys()) for d in sse_data.values()]
    date_sets += [set(d.keys()) for d in szse_data.values()]
    all_dates = sorted(set().union(*date_sets)) if date_sets else []

    # 表头
    ws1.cell(1, 1, '统计日期')
    for i, (name, data) in enumerate(sse_data.items(), 2):
        ws1.cell(1, i, f'{name}（亿份）')

    # 数据行
    for r, date in enumerate(sorted(all_dates), 2):
        ws1.cell(r, 1, date)
        for c, (name, data) in enumerate(sse_data.items(), 2):
            ws1.cell(r, c, data.get(date, None))

    # Sheet2: 深交所ETF数据
    ws2 = wb.create_sheet('深交所ETF')
    ws2.cell(1, 1, '统计日期')
    for i, (name, data) in enumerate(szse_data.items(), 2):
        ws2.cell(1, i, f'{name}（亿份）')

    for r, date in enumerate(sorted(all_dates), 2):
        ws2.cell(r, 1, date)
        for c, (name, data) in enumerate(szse_data.items(), 2):
            ws2.cell(r, c, data.get(date, None))

    # 最新快照便于直接排序和筛选。
    snapshot = []
    for trace in plot_data:
        if trace.get('exchange') not in ('SSE', 'SZSE'):
            continue
        y = trace.get('y', [])
        latest = next((v for v in reversed(y) if v is not None), None)
        prev = next((v for v in reversed(y[:-1]) if v is not None), None) if len(y) > 1 else None
        delta = latest - prev if latest is not None and prev is not None else None
        delta_pct = delta / prev * 100 if delta is not None and prev else None
        snapshot.append((
            trace.get('code', ''),
            trace.get('short_name', trace['name']),
            trace.get('exchange', ''),
            latest,
            delta,
            delta_pct,
        ))
    snapshot.sort(key=lambda row: row[3] if row[3] is not None else float('-inf'), reverse=True)
    ws_snapshot = wb.create_sheet('最新份额', 0)
    headers = ['基金代码', '基金简称', '交易所', '最新份额（亿份）',
               '单日变化（亿份）', '单日变化率']
    ws_snapshot.append(headers)
    for rank, row in enumerate(snapshot, 2):
        ws_snapshot.append([row[0], row[1], row[2], row[3], row[4], row[5]])
        ws_snapshot.cell(rank, 6).number_format = '0.00%'
    ws_snapshot.freeze_panes = 'A2'
    for column, width in {'A': 12, 'B': 24, 'C': 10, 'D': 20, 'E': 20, 'F': 14}.items():
        ws_snapshot.column_dimensions[column].width = width

    # Sheet3: 上证指数
    if index_prices:
        ws3 = wb.create_sheet('上证指数')
        ws3.cell(1, 1, '统计日期')
        ws3.cell(1, 2, '收盘点位')
        for r, (date, price) in enumerate(sorted(index_prices.items()), 2):
            ws3.cell(r, 1, date)
            ws3.cell(r, 2, price)

    wb.save(output_path)
    print(f'✅ Excel 已生成：{output_path}')

# ── 10. HTML 生成 ───────────────────────────────────────────────────────────────

DUAL_THEME_CSS = """
  /* ============ 🌙 深色主题（与主看板联动） ============ */
  [data-theme="dark"]{
    color-scheme:dark;
    --bg:#14161a;--surface:#1b1e24;--surface-soft:#20242c;--border:#2c313a;
    --text:#d7dae0;--muted:#8b93a1;--blue:#69a8ff;--teal:#2dd4bf;--amber:#f5a524;
    --red:#ff7b72;--green:#56d364;--shadow:0 1px 2px rgba(0,0,0,.35)
  }
  [data-theme="dark"] .segmented{background:#171a20}
  [data-theme="dark"] th,[data-theme="dark"] td{border-bottom-color:#262b33}
  [data-theme="dark"] tbody tr:hover{background:#232a36}
  [data-theme="dark"] .exchange-tag.SSE{background:#1d2b3d;color:#7cc4ff}
  [data-theme="dark"] .exchange-tag.SZSE{background:#33290f;color:#ffc069}
  [data-theme="dark"] ::-webkit-scrollbar{width:10px;height:10px}
  [data-theme="dark"] ::-webkit-scrollbar-track{background:#171a20}
  [data-theme="dark"] ::-webkit-scrollbar-thumb{background:#3a4049;border-radius:5px}
"""

DUAL_THEME_JS = """<script>
/* 主题联动：?theme= 参数 / 主看板 postMessage / localStorage */
(function () {
  function normalize(v) { return v === 'dark' ? 'dark' : (v === 'light' ? 'light' : null); }
  function fromQuery() { try { return normalize(new URLSearchParams(location.search).get('theme')); } catch (e) { return null; } }
  function fromHash() { var m = /(?:^|[#&])theme=(dark|light)/.exec(location.hash || ''); return m ? m[1] : null; }
  function fromStorage() { try { return normalize(localStorage.getItem('theme')); } catch (e) { return null; } }
  function apply(t) {
    t = normalize(t) || 'light';
    document.documentElement.setAttribute('data-theme', t);
    document.documentElement.style.colorScheme = t;
    try { localStorage.setItem('theme', t); } catch (e) {}
    if (typeof window.__dualThemeChanged === 'function') {
      try { window.__dualThemeChanged(); } catch (e) {}
    }
  }
  window.dualSetTheme = apply;
  apply(fromQuery() || fromHash() || fromStorage() || 'light');
  window.addEventListener('message', function (ev) {
    var d = ev && ev.data;
    if (d === null || d === undefined) return;
    if (typeof d === 'string') { apply(d); return; }
    if (d.type && d.type !== 'cftc-theme') return;
    apply(d.theme);
  });
  window.addEventListener('storage', function (ev) {
    if (ev && ev.key === 'theme') apply(ev.newValue);
  });
})();
</script>"""

DUAL_THEME_TAIL = """<script>
/* 主题切换后重绘图表。
   Plotly 与自绘 SVG 在绘制的那一刻就把 --grid / --border / --muted 的**取值**固化进了
   图形属性，仅切换 data-theme 不会跟着变——深色网格线留在白底图上会异常显眼。
   各绘制函数都封在各自的 IIFE 内、外部拿不到（此前的 window.layoutConfig 包裹一直没生效，
   因为 layoutConfig 从来不是全局变量），因此改由页面脚本把重绘入口登记到
   window.__dualRedraw，这里只负责在主题变化时逐个调用。 */
(function () {
  window.__dualThemeChanged = function () {
    var fns = window.__dualRedraw || [];
    for (var i = 0; i < fns.length; i++) {
      try { fns[i](); } catch (e) {}
    }
  };
})();
</script>"""


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>宽基 ETF 份额与资金追踪</title>
__DUAL_THEME_JS__
<script src="https://cdn.plot.ly/plotly-2.27.0.min.js"></script>
<style>
  :root{
    --bg:#eef1f5;--surface:#ffffff;--surface-soft:#f7f9fb;--border:#e2e7ee;
    --text:#141b24;--muted:#65707e;--blue:#1a6dd4;--teal:#0d8577;--amber:#b45309;
    --red:#cf3b2e;--green:#12855a;--shadow:0 1px 2px rgba(16,24,40,.05);
    --up:#d93a2b;--down:#0f8a5f;--grid:#eef2f7;--chip:#f2f5f9;--chip-on:#e7eefb;
    --panel:rgba(255,255,255,.80);--panel-bd:rgba(20,27,36,.10);
    --radius:10px
  }
  [data-theme="dark"]{
    --up:#ff6f5f;--down:#3ecf8e;--grid:#232932;--chip:#1e242c;--chip-on:#22303f;
    --panel:rgba(24,28,35,.78);--panel-bd:rgba(255,255,255,.12)
  }
  *,*::before,*::after{box-sizing:border-box;margin:0;padding:0}
  body{background:var(--bg);color:var(--text);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
    font-size:13px;line-height:1.55;-webkit-font-smoothing:antialiased}
  .num{font-variant-numeric:tabular-nums;font-feature-settings:"tnum"}
  .page{max-width:1320px;margin:0 auto;padding:22px 20px 40px}
  .up{color:var(--up)}.down{color:var(--down)}.muted{color:var(--muted)}

  /* ---------- 页面级视图切换：宽基 ETF 份额 / 加密资产 ---------- */
  .viewtabs{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:16px;
    border-bottom:1px solid var(--border);padding-bottom:0}
  .vtab{display:inline-flex;align-items:center;gap:6px;background:transparent;border:1px solid transparent;
    border-bottom:none;color:var(--muted);font-family:inherit;font-size:13px;font-weight:700;
    padding:8px 16px;border-radius:9px 9px 0 0;cursor:pointer;position:relative;top:1px;
    transition:color .16s ease,background .16s ease;white-space:nowrap}
  .vtab .vi{font-size:13px;line-height:1}
  .vtab:hover{color:var(--text)}
  .vtab.on{background:var(--surface);border-color:var(--border);color:var(--text)}
  .vtab.on::after{content:'';position:absolute;left:12px;right:12px;bottom:-1px;height:2px;
    background:var(--blue);border-radius:2px}
  .view{display:none}
  .view.on{display:block}

  /* ---------- header ---------- */
  .hd{display:flex;align-items:flex-start;justify-content:space-between;gap:16px;margin-bottom:16px}
  .hd h1{font-size:22px;letter-spacing:-.4px;font-weight:800;display:flex;align-items:center;gap:9px}
  .hd h1 .dot{width:8px;height:8px;border-radius:50%;background:var(--blue);flex:none}
  .hd h1 .dot.cdot{background:#f7931a;box-shadow:0 0 0 3px rgba(247,147,26,.16)}
  .hd .sub{margin-top:5px;color:var(--muted);font-size:12.5px}
  .hd .sub b{color:var(--text);font-weight:600}
  .hstate{display:flex;flex-direction:column;align-items:flex-end;gap:6px}
  .badge{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;
    background:var(--chip);border:1px solid var(--border);font-size:11.5px;color:var(--muted)}
  .badge i{width:6px;height:6px;border-radius:50%;background:var(--down)}
  .badge.hot i{background:var(--up)}.badge.hot{color:var(--up);border-color:rgba(217,58,43,.28)}
  .stamp{font-size:11px;color:var(--muted)}
  /* 更新按钮 */
  .btnupd{border:1px solid var(--border);background:var(--surface);color:var(--text);
    font:inherit;font-size:11.5px;padding:5px 11px;border-radius:7px;cursor:pointer;
    display:inline-flex;align-items:center;gap:6px;transition:background .15s,border-color .15s}
  .btnupd:hover{background:var(--chip-on);border-color:var(--blue)}
  .btnupd[disabled]{opacity:.62;cursor:default;border-color:var(--border)}
  .btnupd .sp{width:9px;height:9px;border-radius:50%;flex:none;display:none;
    border:1.5px solid var(--muted);border-top-color:transparent;animation:spin .7s linear infinite}
  .btnupd.busy .sp{display:inline-block}
  @keyframes spin{to{transform:rotate(360deg)}}
  .localtag{font-size:10.5px;color:var(--muted);border:1px dashed var(--border);border-radius:6px;
    padding:3px 7px;cursor:pointer;max-width:280px;line-height:1.5}
  .localtag b{color:var(--amber);font-weight:600}
  .localtag:hover{border-color:var(--blue);color:var(--text)}

  /* ---------- verdict ---------- */
  .verdict{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);
    padding:18px 20px 14px;box-shadow:var(--shadow);margin-bottom:16px;position:relative;overflow:hidden}
  .verdict::before{content:'';position:absolute;left:0;top:0;bottom:0;width:3px;background:var(--muted)}
  .verdict.hot::before{background:var(--up)}.verdict.mid::before{background:var(--amber)}
  .vhead{display:flex;justify-content:space-between;align-items:flex-start;gap:20px}
  .vlabel{font-size:11.5px;color:var(--muted);letter-spacing:.3px}
  .vtitle{font-size:24px;font-weight:800;letter-spacing:-.5px;margin:2px 0 6px}
  .vtitle.cool{color:var(--muted)}
  .vreason{font-size:12.5px;color:var(--muted);line-height:1.7;max-width:880px}
  .vstamp{text-align:right;flex:none}
  .vstamp b{display:block;font-size:26px;font-weight:800;line-height:1.1;letter-spacing:-.6px}
  .vstamp b.hl{color:var(--up)}
  .vstamp span{font-size:11px;color:var(--muted)}
  .mgrid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:1px;margin-top:16px;
    background:var(--border);border:1px solid var(--border);border-radius:8px;overflow:hidden}
  .mgrid>div{background:var(--surface);padding:12px 14px}
  .mgrid .k{font-size:11.5px;color:var(--muted)}
  .mgrid .v{font-size:20px;font-weight:800;letter-spacing:-.4px;margin:2px 0 1px}
  .mgrid .v.hl{color:var(--up)}
  .mgrid .n{font-size:10.5px;color:var(--muted);line-height:1.5}
  .bar{height:4px;border-radius:2px;background:var(--grid);margin-top:6px;overflow:hidden}
  .bar>span{display:block;height:100%;background:var(--blue);border-radius:2px}
  .vnote{margin-top:12px;font-size:11px;color:var(--muted);border-top:1px dashed var(--border);padding-top:9px}

  /* ---------- charts ---------- */
  .charts{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-bottom:16px}
  .chartcard,.panel{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);
    box-shadow:var(--shadow)}
  .chartcard{padding:14px 16px 12px;display:flex;flex-direction:column}
  .chead{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;margin-bottom:6px}
  .chead h3{font-size:13.5px;font-weight:700}
  .chead p{font-size:11px;color:var(--muted);margin-top:2px}
  .rng{display:inline-flex;background:var(--chip);border-radius:7px;padding:2px;flex:none}
  .rng button{border:0;background:transparent;color:var(--muted);font:inherit;font-size:11.5px;
    padding:4px 10px;border-radius:5px;cursor:pointer;white-space:nowrap;line-height:1.5}
  .rng button.on{background:var(--surface);color:var(--text);box-shadow:0 1px 2px rgba(16,24,40,.10);font-weight:600}
  .chartbox{position:relative;width:100%;flex:1;min-height:212px;margin-top:4px}
  .chartbox svg{display:block;width:100%;height:auto}
  .chart-tip{position:absolute;display:none;pointer-events:none;z-index:5;padding:5px 8px;border-radius:6px;
    background:var(--panel);border:1px solid var(--panel-bd);backdrop-filter:blur(6px);
    -webkit-backdrop-filter:blur(6px);font-size:11px;line-height:1.5;white-space:nowrap;
    box-shadow:0 6px 18px rgba(16,24,40,.14)}
  .chart-tip b{font-weight:700}
  .cnote{font-size:10.5px;color:var(--muted);line-height:1.6;margin-top:8px;
    border-top:1px dashed var(--border);padding-top:7px}
  .chart-empty{display:flex;align-items:center;justify-content:center;height:210px;color:var(--muted);font-size:12px}

  /* ---------- 长区间趋势（整行两联：成交额 / 净流入） ---------- */
  .charts1{display:grid;grid-template-columns:1fr;gap:16px;margin-bottom:16px}
  .tcard .chartbox{min-height:250px}
  .tcard .chartbox.tall{min-height:300px}
  .sel-bar{display:flex;justify-content:flex-end;align-items:center;height:20px;margin:2px 0 -2px}
  .sel-badge{display:none;padding:3px 9px;border-radius:6px;
    font-size:11px;line-height:1.5;max-width:100%;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;
    background:rgba(240,178,42,.15);border:1px solid rgba(206,152,26,.5);color:var(--text);
    font-variant-numeric:tabular-nums}
  .sel-badge.on{display:block}
  .sel-badge b{font-weight:700}
  .tsvg{width:100%}
  .tsvg svg{display:block;width:100%}
  @media(max-width:720px){
    .tcard .chartbox{min-height:220px}
    .tcard .chartbox.tall{min-height:240px}
    .tcard .chead{flex-direction:column;align-items:stretch;gap:6px}
    .tcard .chead p{font-size:10.5px}
    .tcard .rng{align-self:flex-start;max-width:100%;overflow-x:auto}
    .tcard .rng button{padding:4px 8px;font-size:11px}
    .sel-bar{height:auto;min-height:20px}
    .sel-badge{white-space:normal;font-size:10.5px;overflow:visible}
  }

  /* ---------- trend ---------- */
  .panel{padding:14px 16px 16px;margin-bottom:16px}
  .phead{display:flex;justify-content:space-between;align-items:flex-start;gap:14px;flex-wrap:wrap}
  .phead>div{min-width:0}          /* 窄屏下说明文字能换行，不被 flex 撑成单行溢出 */
  .phead h3{font-size:13.5px;font-weight:700}
  .phead p{font-size:11px;color:var(--muted);margin-top:2px}
  .ctrls{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
  .segmented{display:inline-flex;background:var(--chip);border-radius:7px;padding:2px}
  .segmented button{border:0;background:transparent;color:var(--muted);font:inherit;font-size:11.5px;
    padding:4px 11px;border-radius:5px;cursor:pointer;white-space:nowrap;line-height:1.5}
  .segmented button.active{background:var(--surface);color:var(--text);box-shadow:0 1px 2px rgba(16,24,40,.10);font-weight:600}
  .toggle{display:inline-flex;align-items:center;gap:5px;font-size:11.5px;color:var(--muted);cursor:pointer;user-select:none}
  .toggle input{accent-color:var(--blue)}
  .plotbox{position:relative;margin-top:8px}
  #chart{width:100%;height:520px}
  .chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px;padding-top:10px;border-top:1px dashed var(--border)}
  .chip{display:inline-flex;align-items:center;gap:5px;padding:3px 8px;border-radius:999px;
    border:1px solid var(--border);background:var(--surface);font-size:11px;color:var(--muted);cursor:pointer}
  .chip .cd{width:7px;height:7px;border-radius:50%;flex:none}
  .chip.on{background:var(--chip-on);color:var(--text);border-color:transparent}
  .chip.off{opacity:.45}
  .chip.off .cd{background:var(--muted)!important}
  /* 未勾选标的悬停预览：临时单独显示它的走势 */
  .chip.off.preview{opacity:.95;color:var(--text);border-color:var(--blue);box-shadow:0 0 0 1px var(--blue) inset}
  .chip.off.preview .cd{background:var(--muted)}
  .chipall{font-size:11px;color:var(--blue);cursor:pointer;border:0;background:transparent;padding:3px 4px}
  /* 聚焦单只：下拉 + chips 联动 */
  .fsel{font:inherit;font-size:11.5px;color:var(--text);background:var(--surface);
    border:1px solid var(--border);border-radius:7px;padding:4px 7px;max-width:190px;cursor:pointer}
  .fsel:focus{outline:2px solid var(--blue);outline-offset:-1px}
  .chip.dim{opacity:.3}
  .chip.focus{border-color:var(--blue);box-shadow:0 0 0 1px var(--blue) inset;color:var(--text);font-weight:600}

  /* ---------- crosshair / readout ---------- */
  .etf-cross{position:absolute;inset:0;pointer-events:none;z-index:4;opacity:0}
  .etf-cross .v{position:absolute;width:1px;background:var(--muted);opacity:.6}
  .etf-cross .h{position:absolute;height:1px;background:var(--muted);opacity:.3}
  .etf-cross .dot{position:absolute;width:7px;height:7px;border-radius:50%;box-sizing:border-box;
    border:1.5px solid var(--surface);box-shadow:0 0 0 .5px rgba(0,0,0,.28)}
  /* 份额截至日期：与交易日不一致时提示交易所尚未发布 */
  .pwait{display:inline-block;margin-left:8px;padding:1px 7px;border-radius:999px;
    font-size:10.5px;font-weight:600;letter-spacing:0;vertical-align:middle;
    background:var(--surface-soft);border:1px solid var(--border);color:var(--muted)}
  .pwait.lag{background:rgba(217,119,6,.14);border-color:rgba(217,119,6,.5);color:var(--amber)}
  .etf-cross .dt{position:absolute;transform:translate(-50%,0);padding:2px 7px;border-radius:5px;
    background:var(--text);color:var(--surface);font-size:10.5px;white-space:nowrap}
  .etf-cross .vv{position:absolute;padding:2px 6px;border-radius:5px;background:var(--text);color:var(--surface);
    font-size:10.5px;white-space:nowrap}
  .readout{position:absolute;z-index:5;pointer-events:none;display:none;min-width:150px;max-width:260px;
    padding:8px 10px;border-radius:8px;background:var(--panel);border:1px solid var(--panel-bd);
    backdrop-filter:blur(9px) saturate(1.4);-webkit-backdrop-filter:blur(9px) saturate(1.4);
    box-shadow:0 10px 28px rgba(16,24,40,.16);font-size:11px;line-height:1.5}
  .readout .rhead{font-size:11px;font-weight:700;margin-bottom:5px;padding-bottom:4px;
    border-bottom:1px solid var(--panel-bd);display:flex;justify-content:space-between;gap:10px}
  .readout .rhead em{font-style:normal;font-weight:400;color:var(--muted);font-size:10px}
  .readout .rrow{display:flex;align-items:center;gap:6px;white-space:nowrap}
  .readout .rrow .rd{width:6px;height:6px;border-radius:50%;flex:none}
  .readout .rrow .rn{flex:1;overflow:hidden;text-overflow:ellipsis;color:var(--muted)}
  .readout .rrow .rv{font-weight:700;font-variant-numeric:tabular-nums}
  /* 20 只全开时单列会有 370px 高，挡住半张图；超过 12 行改双列 */
  .readout.wide{max-width:352px;min-width:300px}
  .readout .rgrid{display:flex;gap:12px;align-items:flex-start}
  .readout .rcol{flex:1;min-width:0}

  /* ---------- 相关站点 ---------- */
  .sites{display:flex;flex-wrap:wrap;align-items:center;gap:7px;margin-top:10px;
    padding:7px 10px;border:1px solid var(--border);border-radius:8px;background:var(--surface-soft)}
  .sites .slab{font-size:11px;color:var(--muted);font-weight:600;margin-right:2px}
  .sites .sp{flex:1 1 0;min-width:4px}
  .sites a{font-size:11.5px;color:var(--blue);text-decoration:none;padding:3px 9px;border-radius:999px;
    border:1px solid var(--border);background:var(--surface);white-space:nowrap;transition:.15s}
  .sites a:hover{border-color:var(--blue);background:var(--surface);text-decoration:none}
  @media(max-width:720px){.sites .sp{display:none}}

  /* ---------- table ---------- */
  .tblwrap{overflow-x:auto;margin-top:10px;border:1px solid var(--border);border-radius:8px}
  table{width:100%;border-collapse:collapse;font-size:12px;min-width:1080px}
  thead th{background:var(--surface-soft);color:var(--muted);font-weight:600;font-size:11px;
    text-align:right;padding:9px 10px;white-space:nowrap;border-bottom:1px solid var(--border);position:sticky;top:0;z-index:2}
  thead th:first-child,thead th:nth-child(2){text-align:left}
  thead th button{border:0;background:transparent;color:inherit;font:inherit;cursor:pointer;padding:0}
  thead th button:hover{color:var(--text)}
  thead th.sorted{color:var(--blue)}
  tbody td{padding:8px 10px;border-bottom:1px solid var(--border);text-align:right;vertical-align:middle}
  tbody td:first-child,tbody td:nth-child(2){text-align:left}
  tbody tr:hover{background:var(--surface-soft)}
  tbody tr:last-child td{border-bottom:0}
  .etfname{font-weight:600;display:flex;align-items:center;gap:6px;white-space:nowrap}
  .mkt{font-size:9px;font-weight:600;padding:1px 4px;border-radius:3px;background:var(--chip);color:var(--muted)}
  .etfcode{font-size:10px;color:var(--muted);font-family:Consolas,monospace;margin-top:1px}
  .sub{font-size:10px;color:var(--muted);margin-top:1px}
  .rbar{height:5px;border-radius:3px;background:var(--grid);margin-top:5px;overflow:hidden;width:100%;position:relative}
  .rbar::after{content:'';position:absolute;left:50%;top:0;bottom:0;width:1px;background:var(--border)}
  .rbar>span{display:block;height:100%;border-radius:3px;background:var(--muted)}
  .rbar>span.hot{background:var(--up)}
  .rbar>span.warm{background:var(--amber)}
  tr.total td{background:var(--surface-soft);font-weight:700}
  select,input[type=text]{border:1px solid var(--border);background:var(--surface);color:var(--text);
    font:inherit;font-size:11.5px;padding:5px 8px;border-radius:6px;outline:none}
  select:focus,input[type=text]:focus{border-color:var(--blue)}
  input[type=text]{width:170px}
  .tnote{font-size:10.5px;color:var(--muted);line-height:1.65;margin-top:10px}
  .tnote div{margin-top:5px}
  .tnote b{color:var(--text)}

  /* ---------- footer ---------- */
  .ft{margin-top:18px;border-top:1px solid var(--border);padding-top:14px;font-size:10.5px;
    color:var(--muted);line-height:1.75}
  .ft h4{font-size:11.5px;color:var(--text);margin:10px 0 4px}
  .ft p{margin-top:4px}

  /* ---------- 加密资产现货 ETF 净流量（独立分区；颜色全部走主题变量，亮/暗主题一致） ---------- */
  /* 局部变量：--cc-* 只在 .crypto 作用域内生效，不污染 A 股 ETF 分区 */
  .crypto{
    --cc-bg:linear-gradient(180deg,#ffffff 0%,#f6f8fb 100%);
    --cc-bd:var(--border);
    --cc-card:#f7f9fb;
    --cc-chip:#f2f5f9;
    --cc-line:rgba(20,27,36,.13);
    --cc-accent:#b45309;
    --cc-accentbd:rgba(180,83,9,.32);
    --cc-accentbg:rgba(247,147,26,.10);
    --cc-tipbg:rgba(255,255,255,.97);
    --cc-tipbd:var(--border);
    --cc-tipshadow:0 4px 14px rgba(16,24,40,.14);
    margin-top:18px;border-radius:12px;padding:16px 18px 13px;
    background:var(--cc-bg);border:1px solid var(--cc-bd);box-shadow:var(--shadow)}
  /* 深色主题：区块略亮于页面底色，橙色回到品牌色 #f7931a */
  [data-theme="dark"] .crypto{
    --cc-bg:linear-gradient(180deg,#1e232d 0%,#181c24 100%);
    --cc-bd:#343c4a;--cc-card:rgba(255,255,255,.045);--cc-chip:rgba(255,255,255,.05);
    --cc-line:rgba(255,255,255,.10);--cc-accent:#f7931a;--cc-accentbd:rgba(247,147,26,.34);
    --cc-accentbg:rgba(247,147,26,.13);--cc-tipbg:rgba(10,13,18,.95);--cc-tipbd:#333b49;
    --cc-tipshadow:0 4px 14px rgba(0,0,0,.4)}
  .crypto .chead{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap}
  .crypto h3{font-size:14.5px;margin:0;color:var(--text);display:flex;align-items:center;gap:8px;font-weight:700}
  .crypto .cflag{font-size:9.5px;font-weight:700;letter-spacing:.3px;padding:2px 6px;border-radius:4px;
    background:var(--cc-accentbg);color:var(--cc-accent);border:1px solid var(--cc-accentbd)}
  .crypto .csub{font-size:11px;color:var(--muted);margin:5px 0 0;line-height:1.5}
  /* 区块：规模与持仓 / 现货 ETF 净流量 上下堆叠（原为两个子标签页，现按阅读顺序平铺） */
  .crypto .cblock{margin-top:14px}
  .crypto .cblock + .cblock{margin-top:16px;padding-top:13px;border-top:1px dashed var(--cc-bd)}
  .crypto .cbhead{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap}
  .crypto .cbname{font-size:12.5px;font-weight:700;color:var(--text);display:flex;align-items:center;gap:6px}
  .crypto .cbsub{font-size:10.5px;color:var(--muted)}
  .crypto .cbar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:11px}
  .crypto .cbar .clabel{font-size:10.5px;color:var(--muted)}
  /* 一个币种占一行：左侧读数、右侧图表 */
  .crypto .cgrid{display:grid;grid-template-columns:1fr;gap:12px;margin-top:11px}
  .ccard{background:var(--cc-card);border:1px solid var(--cc-bd);border-radius:10px;padding:12px 14px 10px;
    display:grid;grid-template-columns:minmax(220px,282px) minmax(0,1fr);gap:16px;align-items:center}
  .ccard .cbody{min-width:0}
  .ccard .ch{display:flex;align-items:center;gap:7px;margin-bottom:7px}
  .ccard .cdot{width:8px;height:8px;border-radius:50%;flex:none}
  .ccard .cn{font-size:12.5px;font-weight:700;color:var(--text)}
  .ccard .ctick{font-size:10px;color:var(--muted);font-family:Consolas,monospace}
  .ccard .cdate{font-size:10.5px;color:var(--muted);margin-left:auto;font-variant-numeric:tabular-nums}
  .ccard .cmain{display:flex;align-items:baseline;gap:7px;margin:1px 0 9px}
  .ccard .cv{font-size:25px;font-weight:800;letter-spacing:-.6px;font-variant-numeric:tabular-nums;line-height:1.1}
  .ccard .cu{font-size:10.5px;color:var(--muted)}
  .ccard .cstats{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:7px;margin-bottom:9px}
  .ccard .cstats div{background:var(--cc-chip);border-radius:6px;padding:5px 8px;min-width:0}
  .ccard .cstats span{display:block;font-size:9.5px;color:var(--muted);margin-bottom:1px;white-space:nowrap;
    overflow:hidden;text-overflow:ellipsis}
  .ccard .cstats b{font-size:12px;font-variant-numeric:tabular-nums;font-weight:700;color:var(--text)}
  .ccard .cchart{position:relative;min-width:0}
  .ccard svg{display:block;width:100%}
  /* 图内坐标与网格：用 CSS 类而不是写死 #7c8698 / rgba(255,255,255,...) ，跟随主题切换 */
  .ccard .cgl{stroke:var(--cc-line)}
  .ccard .cax{fill:var(--muted)}
  .ccard .ccum{stroke:var(--text);opacity:.45}
  .ccard .cfoot{font-size:10px;color:var(--muted);margin-top:7px}
  .ccard .cside{min-width:0;border-left:1px dashed var(--cc-bd);padding-left:15px}
  .ccard .clab{font-size:9.5px;color:var(--muted);margin-bottom:6px;letter-spacing:.2px}
  .ccard .ctks{display:flex;flex-wrap:wrap;gap:4px}
  .ccard .ctk{font-size:9.5px;font-family:Consolas,monospace;color:var(--muted);
    background:var(--cc-chip);border:1px solid var(--cc-bd);border-radius:4px;padding:1px 5px}
  .crypto .cnote{font-size:10.5px;color:var(--muted);line-height:1.7;margin-top:11px;
    border-top:1px dashed var(--cc-bd);padding-top:9px}
  .crypto .cnote b{color:var(--text)}
  .crypto .crange{display:flex;gap:4px;flex-wrap:wrap}
  .crypto .crange button{background:var(--cc-chip);border:1px solid var(--cc-bd);color:var(--muted);
    font-size:10.5px;padding:3px 8px;border-radius:5px;cursor:pointer;font-family:inherit}
  .crypto .crange button:hover{color:var(--text)}
  .crypto .crange button.on{background:var(--cc-accentbg);border-color:var(--cc-accentbd);color:var(--cc-accent)}
  .ccard .ctip{position:absolute;pointer-events:none;background:var(--cc-tipbg);border:1px solid var(--cc-tipbd);
    border-radius:6px;padding:5px 8px;font-size:10.5px;color:var(--text);white-space:nowrap;z-index:5;
    opacity:0;transition:opacity .1s;box-shadow:var(--cc-tipshadow)}
  @media(max-width:820px){
    .ccard{grid-template-columns:1fr;gap:9px}
    .ccard .cside{border-left:none;border-top:1px dashed var(--cc-bd);padding:9px 0 0}
  }

  @media(max-width:1100px){.charts{grid-template-columns:1fr}.mgrid{grid-template-columns:repeat(2,minmax(0,1fr))}}
  @media(max-width:720px){
    .page{padding:14px 12px 30px}
    .hd{flex-direction:column;gap:8px}.hstate{flex-direction:row;flex-wrap:wrap;align-items:center;gap:8px}
    .verdict{padding:14px}.vtitle{font-size:20px}.vstamp b{font-size:22px}
    .mgrid{grid-template-columns:repeat(2,minmax(0,1fr))}
    #chart{height:420px}
    .phead{flex-direction:column;gap:8px}
    input[type=text]{width:130px}
    .readout{max-width:190px;font-size:10px}
    /* 窄屏也要保住双列（纵向空间更紧），只把总宽压到视口内 */
    .readout.wide{max-width:min(330px,calc(100vw - 44px));min-width:0}
    /* 7 档区间在 segmented 里放不下会被裁掉，窄屏改成 4 列网格（4+3 两行，视觉更均衡） */
    #rangeCtrl{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:4px;
      width:100%;padding:0;background:transparent;border-radius:0}
    #rangeCtrl button{padding:5px 2px;text-align:center;border-radius:6px;background:var(--chip);font-size:11px}
    #rangeCtrl button.active{background:var(--chip-on);box-shadow:none}
  }
__DUAL_THEME_CSS__
</style>
</head>
<body>
<div class="page">

<nav class="viewtabs" id="viewTabs">
  <button type="button" class="vtab on" data-view="etf"><span class="vi">📊</span>宽基 ETF 份额</button>
  <button type="button" class="vtab" data-view="crypto"><span class="vi">🪙</span>加密资产</button>
</nav>

<div class="view on" data-view="etf">

<header class="hd">
  <div>
    <h1><span class="dot"></span>宽基 ETF 份额与资金追踪</h1>
    <p class="sub">20 只汇金名单宽基 ETF · 份额 / 成交额 / 主动买卖 · 数据截至 <b id="tradeDate">—</b>
      <span id="shareLag"></span></p>
  </div>
  <div class="hstate">
    <span class="badge" id="vbadge"><i></i><span id="vbadgeText">收盘复盘</span></span>
    <span class="stamp" id="stamp">—</span>
    <button class="btnupd" id="btnUpdate" title="从行情源取当日收盘数据，保存在本机浏览器">
      <span class="sp"></span><span id="btnUpdateTxt">更新今日数据</span></button>
    <span class="localtag" id="localTag" style="display:none"></span>
  </div>
</header>

<section class="verdict" id="verdict">
  <div class="vhead">
    <div>
      <div class="vlabel" id="vlabel">今日收盘复盘</div>
      <div class="vtitle" id="vtitle">—</div>
      <div class="vreason" id="vreason">—</div>
    </div>
    <div class="vstamp"><b id="vratio">—</b><span>较20日均额</span></div>
  </div>
  <div class="mgrid" id="mgrid"></div>
  <div class="vnote">名单为 2025 年报历史标签（2026-05 起停止披露），不代表当前持仓；所有结论均由公开量价数据推测，非官方披露。</div>
</section>

<section class="charts">
  <article class="chartcard">
    <div class="chead">
      <div>
        <h3>每日份额变化估算</h3>
        <p>单位：亿份 · 正数净申购，负数净赎回</p>
      </div>
      <div class="rng" id="rngDelta" data-target="delta">
        <button data-n="60">近3月</button><button data-n="120" class="on">近6月</button><button data-n="242">近1年</button>
      </div>
    </div>
    <div class="chartbox" id="chartDelta"><div class="chart-tip"></div></div>
    <p class="cnote" id="deltaNote"></p>
  </article>
  <article class="chartcard">
    <div class="chead">
      <div>
        <h3>加仓指数估算</h3>
        <p>区间首日 = 100 · 高于 100 为估算净加仓</p>
      </div>
      <div class="rng" id="rngIndex" data-target="index">
        <button data-n="60">近3月</button><button data-n="120" class="on">近6月</button><button data-n="242">近1年</button>
      </div>
    </div>
    <div class="chartbox" id="chartIndex"><div class="chart-tip"></div></div>
    <p class="cnote" id="indexNote"></p>
  </article>
</section>

<section class="charts1">
  <article class="chartcard tcard">
    <div class="chead">
      <div>
        <h3>20 只 ETF 日度成交额 与 上证综指</h3>
        <p>柱：池内 20 只合计成交额（亿元，左轴）· 线：上证综指（点，右轴）· 2023 年起 ·
          在图表顶部空白处横向拖动可框选区间，查看该区间合计</p>
      </div>
      <div class="rng" id="rngAmt">
        <button data-n="M1">近1月</button><button data-n="M3">近3月</button><button data-n="M6" class="on">近6月</button>
        <button data-n="Y1">近1年</button><button data-n="Y3">近3年</button><button data-n="ALL">全部</button>
      </div>
    </div>
    <div class="sel-bar"><span class="sel-badge" id="selAmt"></span></div>
    <div class="chartbox tall" id="chartAmt">
      <div class="chart-tip"></div>
      <div class="tsvg" id="svgAmt"></div>
    </div>
    <p class="cnote" id="amtNote">—</p>
  </article>
  <article class="chartcard tcard">
    <div class="chead">
      <div>
        <h3>20 只 ETF 日度净流入（申赎口径）与 上证综指</h3>
        <p>柱：Σ(当日份额 − 上一交易日份额) × 当日收盘价（亿元，左轴）· 线：上证综指（点，右轴）· 2023 年起 ·
          在图表顶部空白处横向拖动可框选区间，查看该区间净流入合计</p>
      </div>
      <div class="rng" id="rngNet">
        <button data-n="M1">近1月</button><button data-n="M3">近3月</button><button data-n="M6" class="on">近6月</button>
        <button data-n="Y1">近1年</button><button data-n="Y3">近3年</button><button data-n="ALL">全部</button>
      </div>
    </div>
    <div class="sel-bar"><span class="sel-badge" id="selNet"></span></div>
    <div class="chartbox tall" id="chartNet">
      <div class="chart-tip"></div>
      <div class="tsvg" id="svgNet"></div>
    </div>
    <p class="cnote" id="netNote">—</p>
  </article>
</section>

<section class="panel">
  <div class="phead">
    <div>
      <h3>份额走势<span class="pwait" id="shareAsOf"></span></h3>
      <p id="chartNote">左轴：亿份 · 右轴：上证指数点位 · 2023 年起</p>
    </div>
    <div class="ctrls">
      <select class="fsel" id="catSel" title="按种类（跟踪指数）筛选：沪深300 / 中证500 / 科创50 / 创业板指…"></select>
      <select class="fsel" id="focusSel" title="只看某一只 ETF（与上证指数叠加）"></select>
      <div class="segmented" id="rangeCtrl">
        <button data-v="M1">近1月</button><button data-v="M3">近3月</button>
        <button data-v="M6" class="active">近6月</button><button data-v="Y1">近1年</button>
        <button data-v="Y2">近2年</button><button data-v="Y3">近3年</button>
        <button data-v="ALL">全部</button>
      </div>
      <div class="segmented" id="modeCtrl">
        <button data-v="ABS" class="active">份额</button><button data-v="LOG">对数</button><button data-v="BASE100">归一</button>
      </div>
      <label class="toggle"><input type="checkbox" id="idxToggle" checked>上证指数</label>
    </div>
  </div>
  <div class="plotbox" id="plotbox">
    <div id="chart"></div>
  </div>
  <div class="chips" id="chips"></div>
</section>

<section class="panel">
  <div class="phead">
    <div>
      <h3>份额明细</h3>
      <p id="tableMeta">—</p>
    </div>
    <div class="ctrls">
      <span class="muted" style="font-size:11.5px">排序</span>
      <select id="sortSel">
        <option value="huijin">汇金历史持仓 → 规模优先</option>
        <option value="amount">今日成交额</option>
        <option value="ratio">放量倍数</option>
        <option value="net">主动净买入</option>
        <option value="mktcap">最新规模</option>
      </select>
      <input type="text" id="q" placeholder="搜代码 / 名称 / 指数">
    </div>
  </div>
  <div class="sites">
    <span class="slab">🔗 相关站点</span>
    <a href="https://etf.maomaoci-a.com/" target="_blank" rel="noopener">毛毛刺 ETF</a>
    <a href="https://brfg.github.io/etf-tracker/" target="_blank" rel="noopener">BRFG ETF Tracker</a>
    <a href="https://hongligu.com/national-team/etf" target="_blank" rel="noopener">红利谷 · 国家队 ETF</a>
    <span class="sp"></span>
    <a href="https://quant.aohan.net/market-observe" target="_blank" rel="noopener">量化 · 市场观察</a>
    <a href="https://etf-turnover-tracker.app.workbuddy.host/?sharecode=2V35TELSL4" target="_blank" rel="noopener">ETF 换手追踪</a>
    <a href="https://jinke.app.workbuddy.host/" target="_blank" rel="noopener">金科 ETF</a>
  </div>
  <div class="tblwrap">
    <table>
      <thead>
        <tr>
          <th><button data-k="name">ETF</button></th>
          <th><button data-k="index">跟踪指数</button></th>
          <th><button data-k="mktcap">规模(亿)</button></th>
          <th><button data-k="amount">成交额(亿)</button></th>
          <th id="thRatio"><button data-k="ratio">较20日均</button></th>
          <th title="外盘−内盘 逐笔主动买卖推算，非资金流向、非申赎"><button data-k="net">主动净买入<sup>①</sup></button></th>
          <th><button data-k="pct">涨跌</button></th>
          <th title="交易所披露总份额，下方为与上一交易日的变化"><button data-k="shares">份额(亿份)<sup>②</sup></button></th>
          <th>近30日成交额</th>
          <th><button data-k="huijin">汇金持仓(25年报·亿份)<sup>③</sup></button></th>
        </tr>
      </thead>
      <tbody id="tbody"></tbody>
    </table>
  </div>
  <div class="tnote">
    <div><b>① 主动净买入</b> = (外盘 − 内盘) ÷ (外盘 + 内盘) × 成交额。外盘是主动买（成交在卖价）、内盘是主动卖（成交在买价），
      所以这只是<b>逐笔成交方向的推算</b>：<b>不是资金净流入，不是基金申赎净流入，也不含大宗交易</b>。ETF 有一二级市场套利对冲，
      同一笔申赎会在二级市场产生反向成交，会稀释该信号。别把它当「国家队买了多少钱」。</div>
    <div><b>② 份额 / 申赎</b> = 上交所、深交所每日披露的 ETF 总份额；下方「较上一交易日」为份额变化的市值估算，
      <b>不是基金公司公布的申赎数据</b>。交易所份额通常在收盘后当晚更新，遇到未发布时本页沿用上一交易日并在表头标注日期。</div>
    <div><b>③ 汇金持仓</b> = 2025 年报前十大持有人中「中央汇金投资 / 中央汇金资管 / 汇金资管单一资产管理计划」的份额合计，
      报告期 <span id="hjPeriod">—</span>。2026-05-01 起新规不再强制披露前十大持有人，此后无法更新，仅作历史标签。</div>
  </div>
</section>

<footer class="ft">
  <h4>口径与数据来源</h4>
  <p><b>成交额 / 涨跌 / 收盘</b>：东方财富日 K 接口；<b>规模</b> = 交易所份额 × 当日收盘价（行情口径，非基金净值口径）；
    <b>20 日均额</b>：取快照交易日之前 20 个交易日的成交额均值，不含当日。</p>
  <p><b>每日份额变化 / 加仓指数</b>：池内 20 只 ETF 的当日份额合计逐日差分；加仓指数 = 100 × 当日池内总份额 ÷ 区间首日总份额，
    刻画净申赎的方向与幅度，<b>不做持仓比例锚定</b>（期初持仓不可验证）。份额缺失的交易日按前值顺延，不产生假跳变。</p>
  <p><b>合规提示</b>：本页所有结论均基于公开行情的量价特征推测，不能证明任何机构当日是否交易；不构成投资建议。
    数据来自第三方公开接口，可能存在延迟、缺失或口径差异，请以基金公司公告与交易所披露为准。投资有风险。</p>
  <p style="margin-top:8px" id="sign">—</p>
</footer>

</div><!-- /view etf -->

<div class="view" data-view="crypto">

<header class="hd">
  <div>
    <h1><span class="dot cdot"></span>加密资产</h1>
    <p class="sub">BTC / ETH 现货 ETF 净流量与规模 · 境外市场 · 美元计价 · 非 A 股
      · 数据截至 <b id="cryptoDate">—</b></p>
  </div>
  <div class="hstate">
    <span class="badge" id="cryptoBadge"><i></i><span id="cryptoBadgeText">境外 · 美元</span></span>
  </div>
</header>

<section class="crypto" id="crypto">
  <div class="chead">
    <div>
      <p class="csub" id="cryptoMeta">—</p>
    </div>
  </div>
  <!-- 规模与持仓：静态快照（更新频率低于每日净流量），按要求独立成块置于净流量之上 -->
  <div class="cblock" data-block="scale">
    <div class="cbhead">
      <span class="cbname">🏦 规模与持仓</span>
      <span class="cbsub">BTC / ETH 现货 ETF 合计净资产与持仓 · 静态快照</span>
    </div>
    <div class="cgrid" id="cryptoScale"></div>
    <div class="cnote" id="cryptoScaleNote">—</div>
  </div>
  <div class="cblock" data-block="flows">
    <div class="cbhead">
      <span class="cbname">📊 现货 ETF 净流量</span>
      <span class="cbsub">当日净申购 − 净赎回 · 柱为当日、白线为所选区间累计</span>
    </div>
    <div class="cbar">
      <span class="clabel">区间</span>
      <div class="crange" id="crRange">
        <button data-n="30">近1月</button>
        <button data-n="90">近3月</button>
        <button data-n="180" class="on">近6月</button>
        <button data-n="365">近1年</button>
        <button data-n="0">全部</button>
      </div>
    </div>
    <div class="cgrid" id="cryptoGrid"></div>
    <div class="cnote" id="cryptoNote">—</div>
  </div>
</section>

<footer class="ft">
  <h4>口径与数据来源</h4>
  <p><b>净流量</b>：各币种全部在美上市现货 ETF 的「当日净申购 − 净赎回」合计，原始单位百万美元，本页折算为亿美元；
    明细来自 <a href="https://farside.co.uk/btc/" target="_blank" rel="noopener">Farside Investors</a>
    （<a href="https://farside.co.uk/bitcoin-etf-flow-all-data/" target="_blank" rel="noopener">核对完整原始表 ↗</a>）。
    <b>规模 / 持仓</b>：同一来源的统计快照，更新频率低于每日净流量。</p>
  <p><b>与宽基 ETF 份额不可直接比较</b>：市场与交易时段不同（美股时段、T+1 结算），口径也不同——
    宽基页是「交易所披露份额差分的市值估算」，这里是基金申赎的官方统计；币本位资产没有「份额」概念。</p>
  <p><b>合规提示</b>：本页仅汇总公开数据，不构成投资建议。数据可能存在延迟、缺失或口径差异，请以发行商公告为准。投资有风险。</p>
  <p style="margin-top:8px" id="csign">—</p>
</footer>

</div><!-- /view crypto -->

</div>

<script>
var SNAP = __SNAP_JSON__;
(function(){
  "use strict";
  var ITEMS = SNAP.items || [];
  var CODES = ITEMS.map(function(i){ return i.code; });
  var byCode = {};
  ITEMS.forEach(function(i){ byCode[i.code] = i; });
  var PALETTE = ['#1f77b4','#ff7f0e','#2ca02c','#d62728','#9467bd','#8c564b','#e377c2','#17becf','#bcbd22','#7f7f7f',
                 '#4e79a7','#f28e2b','#59a14f','#e15759','#b07aa1','#9c755f','#ff9da7','#76b7b2','#edc948','#af7aa1'];
  var COLOR = {};
  CODES.forEach(function(c,i){ COLOR[c] = PALETTE[i % PALETTE.length]; });

  function fmt(n,d){
    if(n===null||n===undefined||!isFinite(Number(n))) return '—';
    d = (d===undefined?2:d);
    return Number(n).toLocaleString('zh-CN',{minimumFractionDigits:d,maximumFractionDigits:d});
  }
  function sgn(n,d){
    if(n===null||n===undefined||!isFinite(Number(n))) return '—';
    return (Number(n)>0?'+':'')+fmt(n,d);
  }
  function cls(n){ return Number(n)>0?'up':(Number(n)<0?'down':''); }
  function el(id){ return document.getElementById(id); }
  function fmtDate(s){
    if(!s || s.length!==8) return s || '—';
    return s.slice(0,4)+'-'+s.slice(4,6)+'-'+s.slice(6,8);
  }
  function weekday(s){
    if(!s || s.length!==10) return '';
    var dt = new Date(s.slice(0,4), parseInt(s.slice(5,7),10)-1, parseInt(s.slice(8,10),10));
    return ['周日','周一','周二','周三','周四','周五','周六'][dt.getDay()];
  }

  // ============ 顶部复盘 ============
  function renderVerdict(){
    var v = SNAP.verdict || {};
    var td = SNAP.trade_date || '';
    el('tradeDate').textContent = td ? (td + ' ' + weekday(td)) : '—';
    var lag = '';
    if(SNAP.shares_date && SNAP.shares_date !== td) lag = ' · 份额至 ' + SNAP.shares_date;
    el('shareLag').textContent = lag;
    el('stamp').textContent = '生成 ' + (SNAP.generated_at || '—');
    var badge = el('vbadge');
    badge.className = 'badge' + (v.level==='hot'?' hot':'');
    el('vbadgeText').textContent = '收盘复盘 · ' + (v.count||0) + ' 只有效';
    el('vlabel').textContent = '今日收盘复盘 · ' + (td||'—') + ' ' + weekday(td);
    var t = el('vtitle'); t.textContent = v.title || '—';
    t.className = 'vtitle' + (v.level==='cool'?' cool':'');
    el('verdict').className = 'verdict' + (v.level==='hot'?' hot':(v.level==='mid'?' mid':''));
    el('vreason').textContent = v.reason || '';
    var r = el('vratio');
    r.textContent = v.ratio ? fmt(v.ratio,2)+'×' : '—';
    r.className = v.ratio>=1.8 ? 'hl' : '';

    var cards = [
      ['池内合计成交额', fmt(v.sum_amt,1)+' 亿', '20日均额 ' + fmt(v.sum_base,1) + ' 亿', ''],
      ['成交额放大倍数', fmt(v.ratio,2)+'×', '阈值 1.8× 为强信号',
        '<div class="bar"><span style="width:'+Math.min(100,(v.ratio||0)/2.5*100).toFixed(1)+'%"></span></div>'],
      ['合计主动净买入', sgn(v.sum_net,1)+' 亿', v.flow_ok ? '逐笔主动买卖推算' : '本次未取到数据', ''],
      ['池内加权涨跌', fmt(v.wpct,2)+'%', '规模加权 · ' + (td||'—'), '']
    ];
    el('mgrid').innerHTML = cards.map(function(c){
      return '<div><div class="k">'+c[0]+'</div><div class="v num">'+c[1]+'</div><div class="n">'+c[2]+'</div>'+c[3]+'</div>';
    }).join('');
    var g = el('mgrid');
    if(v.ratio>=1.8) g.children[1].querySelector('.v').classList.add('hl');
    g.children[2].querySelector('.v').className = 'v num ' + cls(v.sum_net);
    g.children[3].querySelector('.v').className = 'v num ' + cls(v.wpct);
    el('hjPeriod').textContent = SNAP.huijin_period || '—';
    el('sign').textContent = '数据来源：上交所 / 深交所份额 · 东方财富日 K · 腾讯行情外盘内盘 · 证券之星十大持有人（' +
      (SNAP.huijin_period||'—') + '）· 生成 ' + (SNAP.generated_at||'—');
  }

  // ============ 当日行情更新（浏览器端抓取 + 本机保存） ============
  // 静态页没有服务端可写，所以「更新」= 直接从行情源取当日收盘数据，存进本机
  // localStorage；下次打开同一浏览器时自动叠加在快照上。份额只能等 CI 同步。
  var UPD_KEY = 'etf.quote.patch.v1';
  var BASE_ITEMS = JSON.parse(JSON.stringify(SNAP.items || []));
  var BASE_META = {
    trade_date: SNAP.trade_date || '',
    flow_date: SNAP.flow_date || '',
    verdict: JSON.parse(JSON.stringify(SNAP.verdict || {}))
  };

  function meanLast(arr, n){
    if(!arr || !arr.length) return null;
    var a = arr.slice(-n).filter(function(v){ return typeof v === 'number' && isFinite(v); });
    if(!a.length) return null;
    return a.reduce(function(x,y){ return x+y; }, 0) / a.length;
  }

  function jsonp(url, cbName){
    return new Promise(function(res, rej){
      var s = document.createElement('script');
      var settled = false;
      var timer = setTimeout(function(){ done(new Error('timeout')); }, 12000);
      function done(err, data){
        if(settled) return;
        settled = true;
        clearTimeout(timer);
        try{ delete window[cbName]; }catch(e){ window[cbName] = undefined; }
        if(s.parentNode) s.parentNode.removeChild(s);
        if(err) rej(err); else res(data);
      }
      window[cbName] = function(d){ done(null, d); };
      s.onerror = function(){ done(new Error('script error')); };
      s.src = url;
      document.head.appendChild(s);
    });
  }

  function fetchQuotesEast(){
    var ids = ITEMS.map(function(it){ return (it.market==='SSE' ? '1.' : '0.') + it.code; }).join(',');
    var cb = '__etfQ' + Date.now();
    var url = 'https://push2.eastmoney.com/api/qt/ulist.np/get?cb=' + cb +
      '&fltt=2&invt=2&secids=' + encodeURIComponent(ids) +
      '&fields=f2,f3,f6,f12,f18&_=' + Date.now();
    return jsonp(url, cb).then(function(d){
      var out = {}, diff = (d && d.data && d.data.diff) || [];
      diff.forEach(function(x){
        out[x.f12] = {
          price: (typeof x.f2 === 'number') ? x.f2 : null,
          pct: (typeof x.f3 === 'number') ? x.f3 : null,
          amount: (typeof x.f6 === 'number') ? x.f6 / 1e8 : null
        };
      });
      return out;
    });
  }

  function fetchQuotesTencent(){
    var q = ITEMS.map(function(it){ return (it.market==='SSE' ? 'sh' : 'sz') + it.code; }).join(',');
    return fetch('https://qt.gtimg.cn/q=' + q, {mode:'cors', cache:'no-store'})
      .then(function(r){ return r.text(); })
      .then(function(txt){
        var out = {}, date = null;
        txt.split(';').forEach(function(seg){
          var m = seg.match(/v_(\w+)="([^"]*)"/);
          if(!m) return;
          var code = m[1].slice(2), f = m[2].split('~');
          var ts = f[30] || '';
          var d = (/^\d{8}/.test(ts)) ? (ts.slice(0,4)+'-'+ts.slice(4,6)+'-'+ts.slice(6,8)) : null;
          if(d && !date) date = d;
          var o = parseFloat(f[7]), i = parseFloat(f[8]);
          var amtWan = parseFloat(f[37]);
          out[code] = {
            price: parseFloat(f[3]),
            pct: parseFloat(f[32]),
            amount: isFinite(amtWan) ? amtWan / 1e4 : null,
            out: isFinite(o) ? o : null,
            in: isFinite(i) ? i : null
          };
        });
        return {quotes: out, date: date};
      });
  }

  function recomputeVerdict(){
    var amt_i = ITEMS.filter(function(i){ return i.amount; });
    var sum_amt = amt_i.reduce(function(a,b){ return a + b.amount; }, 0);
    var sum_base = amt_i.reduce(function(a,b){ return a + (b.avg20 || 0); }, 0);
    var ratio = sum_base ? sum_amt / sum_base : 0;
    var net_i = ITEMS.filter(function(i){ return i.net !== null && i.net !== undefined; });
    var sum_net = net_i.length ? net_i.reduce(function(a,b){ return a + b.net; }, 0) : null;
    var cap_i = ITEMS.filter(function(i){ return i.mktcap && i.pct !== null; });
    var capw = cap_i.reduce(function(a,b){ return a + b.mktcap; }, 0);
    var wpct = capw ? cap_i.reduce(function(a,b){ return a + b.pct * b.mktcap; }, 0) / capw : null;
    var d_i = ITEMS.filter(function(i){ return i.delta !== null && i.delta !== undefined; });
    var sum_delta = d_i.length ? d_i.reduce(function(a,b){ return a + b.delta; }, 0) : null;
    var sum_sub = d_i.length ? d_i.reduce(function(a,b){ return a + (b.subscr || 0); }, 0) : null;

    var level, title;
    if(ratio >= 1.8 && (sum_net || 0) > 0){ level='hot'; title='大概率上班了'; }
    else if(ratio >= 1.3 && (sum_net || 0) > 0){ level='mid'; title='有护盘迹象'; }
    else if(ratio >= 1.8){ level='mid'; title='放量了，方向不对'; }
    else if(ratio >= 1.3){ level='mid'; title='成交活跃，证据不够'; }
    else { level='cool'; title='没看出上班迹象'; }

    var reason;
    if(sum_net === null){
      reason = '池内 '+amt_i.length+' 只有效标的合计成交 '+fmt(sum_amt,1)+' 亿元，为 20 日均额的 '+
        fmt(ratio,2)+' 倍；主动净买入数据本次未取到，方向无从判断。';
    } else if(level === 'hot'){
      reason = '池内成交额放大到 20 日均额的 '+fmt(ratio,2)+' 倍，主动净买入 '+sgn(sum_net,1)+
        ' 亿元。放量与净买入同向，是典型的护盘量价特征。';
    } else if(level === 'mid' && (sum_net || 0) > 0){
      reason = '成交额放大到 20 日均额的 '+fmt(ratio,2)+' 倍，主动净买入 '+sgn(sum_net,1)+
        ' 亿元，方向偏买但力度还不够构成强信号。';
    } else if(level === 'mid' && sum_net <= 0){
      reason = '成交额放大到 20 日均额的 '+fmt(ratio,2)+' 倍，但主动净买入 '+sgn(sum_net,1)+
        ' 亿元，大额成交未必是买盘，更像换手或出货。';
    } else {
      reason = '成交额只有 20 日均额的 '+fmt(ratio,2)+' 倍，主动净买入 '+sgn(sum_net,1)+' 亿元，量价都平静。';
    }
    if(wpct !== null && wpct < -0.5 && (level === 'hot' || level === 'mid')){
      reason += ' 池内规模加权涨跌 '+fmt(wpct,2)+'%，下跌日放量更符合护盘场景。';
    }
    if(sum_delta){
      reason += ' 份额合计 '+sgn(sum_delta,1)+' 亿份（'+(SNAP.shares_date||'—')+'），对应市值约 '+
        sgn(sum_sub,1)+' 亿元。';
    }
    return {
      level: level, title: title, reason: reason,
      sum_amt: sum_amt, sum_base: sum_base, ratio: ratio,
      sum_net: sum_net, wpct: wpct, sum_delta: sum_delta, sum_subscr: sum_sub,
      count: amt_i.length, flow_ok: net_i.length > 0
    };
  }

  function restoreBase(){
    ITEMS.forEach(function(it, i){
      var b = BASE_ITEMS[i];
      if(!b) return;
      it.price = b.price; it.pct = b.pct; it.amount = b.amount;
      it.avg20 = b.avg20; it.ratio = b.ratio; it.net = b.net;
      it.mktcap = b.mktcap; it.delta = b.delta; it.subscr = b.subscr;
      it.hist = (b.hist || []).slice();
    });
    SNAP.trade_date = BASE_META.trade_date;
    SNAP.flow_date = BASE_META.flow_date;
    SNAP.verdict = JSON.parse(JSON.stringify(BASE_META.verdict));
  }

  function applyPatch(p){
    if(!p || !p.items) return;
    restoreBase();                       // 连点或重复加载时以快照为基线，避免叠加
    ITEMS.forEach(function(it){
      var x = p.items[it.code];
      if(!x) return;
      var oldHist = (it.hist || []).slice();
      var avg = meanLast(oldHist, 20);
      if(typeof x.price === 'number' && x.price > 0) it.price = x.price;
      if(typeof x.pct === 'number') it.pct = x.pct;
      if(typeof x.amount === 'number' && x.amount > 0){
        it.amount = x.amount;
        it.avg20 = avg;
        it.ratio = avg ? x.amount / avg : null;
        it.hist = oldHist.concat([x.amount]).slice(-30);
      }
      if(typeof x.net === 'number') it.net = x.net;
      if(it.shares && it.price) it.mktcap = it.shares * it.price;
    });
    if(p.date){ SNAP.trade_date = p.date; SNAP.flow_date = p.date; }
    SNAP.verdict = recomputeVerdict();
  }

  function readPatch(){
    try{ return JSON.parse(localStorage.getItem(UPD_KEY) || 'null'); }catch(e){ return null; }
  }

  function updateLocalTag(){
    var t = el('localTag');
    if(!t) return;
    var p = readPatch();
    // 与快照基线比较，不能与已应用的 SNAP.trade_date 比（apply 后两者相等会误判为过期）
    if(!p || !p.ts || !(p.date > (BASE_META.trade_date || ''))){ t.style.display = 'none'; return; }
    var d = new Date(p.ts);
    var hh = ('0'+d.getHours()).slice(-2), mm = ('0'+d.getMinutes()).slice(-2);
    t.style.display = 'inline-block';
    t.innerHTML = '本机已更新 <b>'+p.date+' '+hh+':'+mm+'</b> · 份额仍为 T-1 · 点此还原';
    t.title = '行情数据只保存在当前浏览器，不会同步给其他人；点击可清除并还原为快照';
    t.onclick = function(){
      try{ localStorage.removeItem(UPD_KEY); }catch(e){}
      restoreBase();
      renderVerdict(); renderTable(); updateLocalTag();
    };
  }

  function runUpdate(){
    var btn = el('btnUpdate'), txt = el('btnUpdateTxt');
    if(!btn || btn.disabled) return;
    btn.disabled = true; btn.classList.add('busy');
    txt.textContent = '更新中…';
    Promise.all([
      fetchQuotesEast().catch(function(){ return null; }),
      fetchQuotesTencent().catch(function(){ return null; })
    ]).then(function(r){
      var em = r[0], tc = r[1];
      if(!em && !tc) throw new Error('两个行情源都不可用');
      var date = (tc && tc.date) || null;
      if(!date){
        var now = new Date();
        date = now.getFullYear() + '-' + ('0'+(now.getMonth()+1)).slice(-2) + '-' + ('0'+now.getDate()).slice(-2);
      }
      var patch = {date: date, ts: Date.now(), items: {}};
      // 非交易日（周末/节假日）行情源返回的是上一交易日，与快照相同就没必要存
      if(BASE_META.trade_date && date <= BASE_META.trade_date){
        txt.textContent = '已是最新（'+date+'）';
        setTimeout(function(){ txt.textContent = '更新今日数据'; }, 2600);
        return null;
      }
      ITEMS.forEach(function(it){
        var a = (em && em[it.code]) || null;
        var b = (tc && tc.quotes[it.code]) || null;
        var price = (a && a.price) || (b && b.price) || null;
        var pct = (a && typeof a.pct === 'number') ? a.pct : (b && typeof b.pct === 'number' ? b.pct : null);
        var amount = (a && a.amount) || (b && b.amount) || null;
        var net = null;
        if(b && b.out > 0 && b.in > 0 && amount) net = (b.out - b.in) / (b.out + b.in) * amount;
        patch.items[it.code] = {price: price, pct: pct, amount: amount, net: net};
      });
      applyPatch(patch);
      try{ localStorage.setItem(UPD_KEY, JSON.stringify(patch)); }catch(e){}
      renderVerdict(); renderTable(); updateLocalTag();
      txt.textContent = '已更新 ' + date;
      setTimeout(function(){ if(!btn.disabled) txt.textContent = '更新今日数据'; }, 2600);
    }).catch(function(){
      txt.textContent = '更新失败，点击重试';
      setTimeout(function(){ txt.textContent = '更新今日数据'; }, 2600);
    }).then(function(){
      btn.disabled = false; btn.classList.remove('busy');
    });
  }

  function initUpdate(){
    var btn = el('btnUpdate');
    if(btn) btn.addEventListener('click', runUpdate);
    var p = readPatch();
    // 快照已经追平（或超过）本地补丁时就丢弃，避免显示过期标记
    if(p && p.date && SNAP.trade_date && p.date > SNAP.trade_date){
      applyPatch(p);
      renderVerdict(); renderTable();
    }else if(p){
      try{ localStorage.removeItem(UPD_KEY); }catch(e){}
    }
    updateLocalTag();
  }

  // ============ 份额序列（前值顺延） ============
  var RANGE = {delta:120, index:120};

  function seriesData(n){
    var H = SNAP.shares || {}, dates = SNAP.dates || [];
    if(dates.length < 2) return null;
    n = Math.max(8, Math.min(n || 120, dates.length - 1));
    var wd = dates.slice(Math.max(0, dates.length - 1 - n));
    // 只统计区间首尾都有份额的标的：中途上市/补数会让「池内总份额」凭空跳变，
    // 那不是申赎，必须剔除，否则加仓指数会出现假台阶
    var first = H[wd[0]] || {}, lastRow = H[wd[wd.length-1]] || {};
    var pool = CODES.filter(function(c){
      return first[c]!==undefined && first[c]!==null && lastRow[c]!==undefined && lastRow[c]!==null;
    });
    var last = {}, tot = [];
    wd.forEach(function(d){
      var row = H[d] || {};
      pool.forEach(function(c){ if(row[c]!==undefined && row[c]!==null) last[c]=row[c]; });
      var s = 0;
      pool.forEach(function(c){ if(last[c]!==undefined) s += last[c]; });
      tot.push(s);
    });
    var deltas = [];
    for(var i=1;i<wd.length;i++) deltas.push({date:wd[i], d: tot[i]-tot[i-1]});
    var base = tot[0] || 1;
    var idx = wd.map(function(d,i){ return {date:d, v:100*tot[i]/base}; });
    return {dates:wd, deltas:deltas, idx:idx, pool:pool.length, skipped:CODES.length-pool.length};
  }

  function dShort(d){ return d && d.length===10 ? d.slice(5) : d; }
  function dAxis(d,big){ if(!d||d.length!==10) return d||''; return big ? d.slice(2,4)+'/'+d.slice(5,7) : d.slice(5); }
  function niceMax(v){
    if(v<=0) return 1;
    var p = Math.pow(10, Math.floor(Math.log(v)/Math.LN10));
    var m = [1,2,2.5,5,10];
    for(var i=0;i<m.length;i++){ if(m[i]*p>=v) return m[i]*p; }
    return 10*p;
  }

  function tipShow(box, tip, html, x, y){
    tip.innerHTML = html;
    tip.style.display = 'block';
    var bw = box.clientWidth, tw = tip.offsetWidth;
    tip.style.left = Math.max(4, Math.min(bw-tw-4, x-tw/2)) + 'px';
    tip.style.top = Math.max(0, y - tip.offsetHeight - 12) + 'px';
  }
  function bindHits(box, sel, data, build){
    var tip = box.querySelector('.chart-tip');
    box.querySelectorAll('.hit').forEach(function(r){
      var i = +r.getAttribute('data-i');
      function show(ev){
        var rc = box.getBoundingClientRect();
        var cx = (ev.touches && ev.touches[0] ? ev.touches[0].clientX : ev.clientX) - rc.left;
        var cy = (ev.touches && ev.touches[0] ? ev.touches[0].clientY : ev.clientY) - rc.top;
        tipShow(box, tip, build(data[i]), cx, cy);
      }
      r.addEventListener('mousemove', show);
      r.addEventListener('touchstart', show, {passive:true});
      r.addEventListener('mouseleave', function(){ tip.style.display='none'; });
    });
  }

  // ============ 每日份额变化（柱） ============
  function renderBarChart(data){
    var box = el('chartDelta');
    var tip = box.querySelector('.chart-tip');
    if(!data){
      box.innerHTML = '<div class="chart-empty">份额快照不足两个交易日</div>';
      return;
    }
    var cw = box.clientWidth || 620;
    var mob = cw < 460;
    var W = Math.max(320, Math.round(cw)), Hh = mob ? 200 : 226, pl = 52, pr = 12, pt = 14, pb = 26;
    var fs = mob ? 11 : 10.5, pw = W-pl-pr, ph = Hh-pt-pb;
    var big = data.deltas[0].date.slice(0,4) !== data.deltas[data.deltas.length-1].date.slice(0,4);
    var vals = data.deltas.map(function(x){ return x.d; });
    var m = niceMax(Math.max.apply(null, vals.map(Math.abs)) || 1);
    var y0 = pt + ph/2, sx = pw/data.deltas.length;
    var bw = Math.max(1, Math.min(30, sx*0.62));
    var g = '';
    [m, m/2, 0, -m/2, -m].forEach(function(v){
      var y = y0 - v/m*(ph/2);
      g += '<line x1="'+pl+'" y1="'+y.toFixed(1)+'" x2="'+(W-pr)+'" y2="'+y.toFixed(1)+
           '" stroke="var(--grid)" stroke-width="1"/>'+
           '<text x="'+(pl-6)+'" y="'+(y+3.5).toFixed(1)+'" text-anchor="end" font-size="'+fs+'" fill="var(--muted)">'+
           (v===0?'0':fmt(v, Math.abs(m)<10?1:0))+'</text>';
    });
    var n = data.deltas.length, step = Math.ceil(n/(mob?4:7));
    data.deltas.forEach(function(x,i){
      if(i%step!==0 && i!==n-1) return;
      g += '<text x="'+(pl+sx*(i+0.5)).toFixed(1)+'" y="'+(Hh-8)+'" text-anchor="middle" font-size="'+fs+
           '" fill="var(--muted)">'+dAxis(x.date,big)+'</text>';
    });
    data.deltas.forEach(function(x,i){
      var hgt = Math.max(1.2, Math.abs(x.d)/m*(ph/2));
      var cx = pl + sx*(i+0.5);
      g += '<rect x="'+(cx-bw/2).toFixed(1)+'" y="'+(x.d>=0?y0-hgt:y0).toFixed(1)+'" width="'+bw.toFixed(1)+
           '" height="'+hgt.toFixed(1)+'" rx="'+(bw>=3?1.5:0)+'" fill="'+(x.d>=0?'var(--up)':'var(--down)')+'"/>';
    });
    data.deltas.forEach(function(x,i){
      g += '<rect class="hit" data-i="'+i+'" x="'+(pl+sx*i).toFixed(1)+'" y="'+pt+'" width="'+sx.toFixed(1)+
           '" height="'+ph+'" fill="transparent" style="cursor:crosshair"/>';
    });
    box.innerHTML = '<svg viewBox="0 0 '+W+' '+Hh+'" width="100%" style="height:'+Hh+'px">'+
      '<text x="6" y="11" font-size="'+fs+'" fill="var(--muted)">亿份</text>'+g+'</svg>';
    box.appendChild(tip);
    bindHits(box, '.hit', data.deltas, function(x){
      return '<b>'+x.date+'</b><br>份额变化 <span class="'+cls(x.d)+'">'+sgn(x.d,2)+' 亿份</span>';
    });
  }

  // ============ 加仓指数（线） ============
  function renderIndexChart(data){
    var box = el('chartIndex');
    var tip = box.querySelector('.chart-tip');
    if(!data){
      box.innerHTML = '<div class="chart-empty">份额快照不足两个交易日</div>';
      return;
    }
    var cw = box.clientWidth || 620;
    var mob = cw < 460;
    var W = Math.max(320, Math.round(cw)), Hh = mob ? 200 : 226, pl = 52, pr = 12, pt = 14, pb = 26;
    var fs = mob ? 11 : 10.5, pw = W-pl-pr, ph = Hh-pt-pb;
    var big = data.idx[0].date.slice(0,4) !== data.idx[data.idx.length-1].date.slice(0,4);
    var vs = data.idx.map(function(x){ return x.v; });
    var lo = Math.min(100, Math.min.apply(null, vs)), hi = Math.max(100, Math.max.apply(null, vs));
    var pad = Math.max(0.6, (hi-lo)*0.18); lo -= pad; hi += pad;
    // 刻度取整：先按 1/2/2.5/5×10^n 选步长，再把上下界贴到步长整数倍，避免出现 6.2 / 33.3 这种读数
    var rawStep = (hi-lo)/4, mag = Math.pow(10, Math.floor(Math.log(rawStep)/Math.LN10)), step = 10*mag;
    [1,2,2.5,5,10].some(function(m){ if(m*mag >= rawStep){ step = m*mag; return true; } return false; });
    lo = Math.floor(lo/step)*step; hi = Math.ceil(hi/step)*step;
    var ticks = [];
    for(var tv=lo; tv<=hi+step*0.001; tv+=step) ticks.push(Math.round(tv*1000)/1000);
    function Y(v){ return pt + (hi-v)/(hi-lo)*ph; }
    function X(i){ return pl + (data.idx.length===1 ? pw/2 : pw*i/(data.idx.length-1)); }
    var g = '';
    ticks.forEach(function(v){
      var y = Y(v);
      g += '<line x1="'+pl+'" y1="'+y.toFixed(1)+'" x2="'+(W-pr)+'" y2="'+y.toFixed(1)+'" stroke="var(--grid)"/>'+
           '<text x="'+(pl-6)+'" y="'+(y+3.5).toFixed(1)+'" text-anchor="end" font-size="'+fs+'" fill="var(--muted)">'+fmt(v,step<1?1:0)+'</text>';
    });
    var yb = Y(100);
    g += '<line x1="'+pl+'" y1="'+yb.toFixed(1)+'" x2="'+(W-pr)+'" y2="'+yb.toFixed(1)+
         '" stroke="var(--muted)" stroke-opacity=".5" stroke-dasharray="4 4"/>'+
         '<text x="'+(W-pr)+'" y="'+(yb-5).toFixed(1)+'" text-anchor="end" font-size="'+fs+'" fill="var(--muted)">基期 100</text>';
    var n = data.idx.length, step = Math.ceil(n/(mob?4:7));
    data.idx.forEach(function(x,i){
      if(i%step!==0 && i!==n-1) return;
      g += '<text x="'+X(i).toFixed(1)+'" y="'+(Hh-8)+'" text-anchor="middle" font-size="'+fs+
           '" fill="var(--muted)">'+dAxis(x.date,big)+'</text>';
    });
    var pts = data.idx.map(function(x,i){ return X(i).toFixed(1)+','+Y(x.v).toFixed(1); }).join(' ');
    g += '<path d="M'+pl+','+Y(lo).toFixed(1)+' L'+pts.replace(/ /g,' L')+' L'+X(n-1).toFixed(1)+','+Y(lo).toFixed(1)+' Z" fill="var(--blue)" fill-opacity=".08"/>';
    g += '<polyline points="'+pts+'" fill="none" stroke="var(--blue)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>';
    var dots = n<=70 ? data.idx.map(function(x,i){return i;}) : [n-1];
    dots.forEach(function(i){
      g += '<circle cx="'+X(i).toFixed(1)+'" cy="'+Y(data.idx[i].v).toFixed(1)+'" r="3" fill="var(--blue)" stroke="var(--surface)" stroke-width="1.5"/>';
    });
    data.idx.forEach(function(x,i){
      g += '<rect class="hit" data-i="'+i+'" x="'+(pl+pw*i/n).toFixed(1)+'" y="'+pt+'" width="'+(pw/n).toFixed(1)+
           '" height="'+ph+'" fill="transparent" style="cursor:crosshair"/>';
    });
    box.innerHTML = '<svg viewBox="0 0 '+W+' '+Hh+'" width="100%" style="height:'+Hh+'px">'+
      '<text x="6" y="11" font-size="'+fs+'" fill="var(--muted)">指数</text>'+g+'</svg>';
    box.appendChild(tip);
    bindHits(box, '.hit', data.idx, function(x){
      var i = data.idx.indexOf(x), prev = i>0 ? data.idx[i-1].v : null;
      return '<b>'+x.date+'</b><br>加仓指数 <b>'+fmt(x.v,2)+'</b>'+
        (prev!==null ? '<br>较前日 <span class="'+cls(x.v-prev)+'">'+sgn(x.v-prev,2)+'</span>' : '');
    });
  }

  function renderCharts(){
    renderTrend();
    var bd = seriesData(RANGE.delta), ld = seriesData(RANGE.index);
    renderBarChart(bd); renderIndexChart(ld);
    if(!bd){ el('deltaNote').textContent=''; el('indexNote').textContent=''; return; }
    var b0 = bd.dates[0], b1 = bd.dates[bd.dates.length-1];
    el('deltaNote').innerHTML = '<b>估算方法：</b>池内 '+bd.pool+' 只 ETF「当日份额 − 上一交易日份额」加总，正数计申购、负数计赎回；'+
      '区间 '+b0+' ~ '+b1+'（'+(bd.deltas.length)+' 个交易日）。日度份额变化均视为汇金操作只是参考口径，'+
      '实际也可能来自其他机构或个人投资者；此为近似推算，非官方披露数据。'+
      (bd.skipped ? '（'+bd.skipped+' 只在区间内缺数，未计入）' : '');
    el('indexNote').innerHTML = '<b>估算方法：</b>100 × 当日池内总份额 ÷ 区间首日（'+b0+'）总份额，区间 '+b0+' ~ '+b1+'。'+
      '高于 100 = 这段区间估算净加仓，低于 100 = 净减仓。<b>不等于真实持仓比例</b>：定期报告已停止披露前十名持有人，期初持仓不可验证。';
  }

  // ============ 加密资产现货 ETF 净流量（独立区块，不与 A 股 ETF 混算） ============
  var CR_META = {
    btc:{label:'比特币现货 ETF', tick:'BTC', color:'#f7931a'},
    eth:{label:'以太坊现货 ETF', tick:'ETH', color:'#627eea'}
  };
  var CR_NEG = '#3fb950';          // 净赎回：统一绿色，与 A 股「跌绿」一致
  var crWin = 180;

  function crData(key){
    var o = (SNAP.crypto || {})[key];
    if(!o || !o.flows || !o.flows.length) return null;
    var all = o.flows;
    var rows = crWin > 0 ? all.slice(-crWin) : all.slice();
    var cum = 0;
    var series = rows.map(function(r){ cum += r[1]; return {d:r[0], v:r[1], c:cum}; });
    var total = 0;
    rows.forEach(function(r){ total += r[1]; });   // 区间累计，与白线口径一致
    return {meta:o, rows:series, total:total, all:all};
  }

  function crCard(key){
    var o = crData(key);
    if(!o) return '';
    var M = CR_META[key], last = o.all[o.all.length-1];
    var sum = function(arr){ var s=0; arr.forEach(function(r){ s += r[1]; }); return s; };
    var w5 = sum(o.all.slice(-5)), w20 = sum(o.all.slice(-20));
    var col = function(v){ return v >= 0 ? M.color : CR_NEG; };
    var yi  = function(v){ return sgn(v/100, 2); };   // 百万美元 → 亿美元
    var cnt = o.all.length;
    return '<div class="ccard" data-a="'+key+'">'+
      '<div class="cbody">'+
        '<div class="ch"><span class="cdot" style="background:'+M.color+'"></span>'+
          '<span class="cn">'+M.label+'</span><span class="ctick">'+M.tick+'</span>'+
          '<span class="cdate">'+last[0]+'</span></div>'+
        '<div class="cmain"><span class="cv" style="color:'+col(last[1])+'">'+yi(last[1])+'</span>'+
          '<span class="cu">亿美元 · 最新单日净流</span></div>'+
        '<div class="cstats">'+
          '<div><span>区间累计</span><b style="color:'+col(o.total)+'">'+yi(o.total)+'</b></div>'+
          '<div><span>近 5 日</span><b style="color:'+col(w5)+'">'+yi(w5)+'</b></div>'+
          '<div><span>近 20 日</span><b style="color:'+col(w20)+'">'+yi(w20)+'</b></div>'+
        '</div>'+
        '<div class="cfoot">单位亿美元 · '+cnt+' 个交易日 · '+(o.meta.tickers ? o.meta.tickers.length : 0)+' 只成分基金</div>'+
      '</div>'+
      '<div class="cchart"><div class="ctip"></div></div>'+
    '</div>';
  }

  function crScaleCard(key){
    var m = (SNAP.crypto || {})[key];
    if(!m) return '';
    var M = CR_META[key];
    var aum = m.aum_musd ? m.aum_musd / 100 : null;       // 百万美元 → 亿美元
    var n = (m.tickers || []).length;
    var avg = (aum && n) ? aum / n : null;
    var hold = m.holdings ? m.holdings / 10000 : null;    // 枚 → 万枚
    var chips = (m.tickers || []).map(function(t){ return '<span class="ctk">'+t+'</span>'; }).join('');
    return '<div class="ccard" data-a="'+key+'">'+
      '<div class="cbody">'+
        '<div class="ch"><span class="cdot" style="background:'+M.color+'"></span>'+
          '<span class="cn">'+M.label+'</span><span class="ctick">'+M.tick+'</span>'+
          '<span class="cdate">'+m.as_of+'</span></div>'+
        '<div class="cmain"><span class="cv" style="color:'+M.color+'">'+
          (aum==null?'—':fmt(aum, aum>=100?0:1))+'</span>'+
          '<span class="cu">亿美元 · 现货 ETF 合计规模</span></div>'+
        '<div class="cstats">'+
          '<div><span>成分基金</span><b>'+n+' 只</b></div>'+
          '<div><span>平均单只</span><b>'+(avg==null?'—':fmt(avg,1)+' 亿')+'</b></div>'+
          '<div><span>'+(key==='btc'?'ETF 合计持仓':'成立日')+'</span><b>'+
            (key==='btc'
              ? (hold==null?'—':fmt(hold,2)+' 万枚')
              : (m.launch || '—'))+'</b></div>'+
        '</div>'+
        '<div class="cfoot">成立 '+(m.launch||'—')+' · 数据源 '+(m.provider||'—')+'</div>'+
      '</div>'+
      '<div class="cside">'+
        '<div class="clab">成分基金代码（'+(m.provider||'—')+'）</div>'+
        '<div class="ctks">'+(chips || '<span class="ctk">—</span>')+'</div>'+
      '</div>'+
    '</div>';
  }

  function crChart(host, o, M){
    var W = Math.max(260, Math.round(host.clientWidth || 420)), H = W < 520 ? 158 : 176;
    var pl = 40, pr = 34, pt = 18, pb = 19, pw = W-pl-pr, ph = H-pt-pb;
    var rows = o.rows, n = rows.length;
    if(!n){ host.innerHTML = '<div class="chart-empty">无数据</div>'; return; }
    var m = niceMax(Math.max.apply(null, rows.map(function(r){ return Math.abs(r.v); })) || 1);
    var y0 = pt + ph/2, sx = pw/n, bw = Math.max(1, Math.min(20, sx*0.66)), g = '';
    var yt = function(v){ var x = v/100; return Math.abs(x-Math.round(x))<0.05 ? String(Math.round(x)) : x.toFixed(1); };
    [m, m/2, 0, -m/2, -m].forEach(function(v){
      var y = y0 - v/m*(ph/2);
      g += '<line x1="'+pl+'" y1="'+y.toFixed(1)+'" x2="'+(W-pr)+'" y2="'+y.toFixed(1)+'" class="cgl"/>'+
           '<text x="'+(pl-5)+'" y="'+(y+3.2).toFixed(1)+'" text-anchor="end" font-size="9" class="cax">'+
           (v===0 ? '0' : yt(v))+'</text>';
    });
    var step = Math.max(1, Math.ceil(n/5));
    rows.forEach(function(r,i){
      if(i%step!==0 && i!==n-1) return;
      g += '<text x="'+(pl+sx*(i+0.5)).toFixed(1)+'" y="'+(H-6)+'" text-anchor="middle" font-size="9" class="cax">'+
           r.d.slice(5)+'</text>';
    });
    rows.forEach(function(r,i){
      var h = Math.max(1, Math.abs(r.v)/m*(ph/2)), cx = pl + sx*(i+0.5);
      g += '<rect x="'+(cx-bw/2).toFixed(1)+'" y="'+(r.v>=0?y0-h:y0).toFixed(1)+'" width="'+bw.toFixed(1)+
           '" height="'+h.toFixed(1)+'" rx="'+(bw>=3?1:0)+'" fill="'+(r.v>=0?M.color:CR_NEG)+'" opacity="'+
           (r.v>=0?'.92':'.85')+'"/>';
    });
    var cmin = Math.min.apply(null, rows.map(function(r){ return r.c; }));
    var cmax = Math.max.apply(null, rows.map(function(r){ return r.c; }));
    var span = Math.max(1e-6, cmax-cmin);
    var pts = rows.map(function(r,i){
      return (pl+sx*(i+0.5)).toFixed(1)+','+(pt+ph-(r.c-cmin)/span*ph).toFixed(1);
    }).join(' ');
    g += '<polyline points="'+pts+'" class="ccum" fill="none" stroke-width="1.25"/>'+
         '<text x="'+(W-pr+4)+'" y="'+(pt+4)+'" font-size="9" class="cax">'+fmt(cmax/100,0)+'</text>'+
         '<text x="'+(W-pr+4)+'" y="'+(pt+ph)+'" font-size="9" class="cax">'+fmt(cmin/100,0)+'</text>';
    rows.forEach(function(r,i){
      g += '<rect class="chit" data-i="'+i+'" x="'+(pl+sx*i).toFixed(1)+'" y="'+pt+'" width="'+
           sx.toFixed(1)+'" height="'+ph+'" fill="transparent"/>';
    });
    var tip = host.querySelector('.ctip');
    host.innerHTML = '<div class="ctip"></div><svg viewBox="0 0 '+W+' '+H+'" style="height:'+H+'px">'+g+'</svg>';
    tip = host.querySelector('.ctip');
    host.querySelectorAll('.chit').forEach(function(h){
      h.addEventListener('mouseenter', function(){
        var r = rows[+h.getAttribute('data-i')];
        tip.innerHTML = '<b>'+r.d+'</b><br>当日 <span style="color:'+(r.v>=0?M.color:CR_NEG)+'">'+
          sgn(r.v/100,2)+'</span> 亿美元<br>区间累计 <span style="color:var(--text)">'+sgn(r.c/100,2)+'</span>';
        tip.style.opacity = '1';
        var hr = h.getBoundingClientRect(), br = host.getBoundingClientRect();
        var left = hr.left - br.left + hr.width/2 - tip.offsetWidth/2;
        left = Math.max(0, Math.min(left, br.width - tip.offsetWidth));
        tip.style.left = left+'px';
        tip.style.top = Math.max(0, hr.top - br.top - tip.offsetHeight - 6)+'px';
      });
      h.addEventListener('mouseleave', function(){ tip.style.opacity = '0'; });
    });
  }

  function renderCryptoScale(C){
    var box = el('cryptoScale');
    if(!box) return;
    var note = el('cryptoScaleNote');
    if(!C.btc && !C.eth){
      box.innerHTML = '<div style="color:var(--muted);font-size:12px;padding:12px 2px">加密 ETF 规模数据暂不可用</div>';
      if(note) note.textContent = '';
      return;
    }
    box.innerHTML = crScaleCard('btc') + crScaleCard('eth');
    if(note) note.innerHTML =
      '<b>口径：</b>规模 = 该币种全部在美上市现货 ETF 的合计净资产（AUM），持仓 = 这批 ETF 合计持有的币数；'+
      '两项均取自 <a href="https://farside.co.uk/btc/" target="_blank" rel="noopener" style="color:var(--blue)">Farside Investors</a>'+
      ' 经 kzgflow 发布的统计快照，更新频率低于每日净流量，可能滞后于最新交易日。'+
      '<b>与宽基 ETF 份额不可直接比较</b>：币本位资产没有「份额」概念，AUM 随币价波动，'+
      '宽基页的规模是「交易所份额 × 收盘价」的行情口径。仅作公开数据汇总，不构成投资建议。';
  }

  function renderCrypto(){
    var box = el('cryptoGrid');
    var C = SNAP.crypto || {};
    renderCryptoScale(C);
    if(!box) return;
    if(!C.btc && !C.eth){
      box.innerHTML = '<div style="color:var(--muted);font-size:12px;padding:12px 2px">加密 ETF 数据暂不可用（抓取失败且无本地缓存，下轮生成会重试）</div>';
      el('cryptoMeta').textContent = '数据暂不可用';
      el('cryptoNote').textContent = '';
      return;
    }
    box.innerHTML = crCard('btc') + crCard('eth');
    ['btc','eth'].forEach(function(k){
      var o = crData(k);
      if(!o) return;
      var host = box.querySelector('.ccard[data-a="'+k+'"] .cchart');
      if(host) crChart(host, o, CR_META[k]);
    });
    var parts = [], rt = '';
    ['btc','eth'].forEach(function(k){
      var m = C[k];
      if(!m) return;
      parts.push(k.toUpperCase()+' '+(m.tickers ? m.tickers.length : 0)+' 只 · 至 '+m.as_of);
      if(!rt && m.retrieved_at) rt = m.retrieved_at;
    });
    el('cryptoMeta').innerHTML = 'Farside Investors 口径 · '+parts.join(' ｜ ')+
      (rt ? ' · 源核验 '+rt.replace('T',' ').replace('Z',' UTC') : '')+
      ' · <a href="https://farside.co.uk/bitcoin-etf-flow-all-data/" target="_blank" rel="noopener" '+
      'style="color:var(--blue);text-decoration:none;border-bottom:1px dashed var(--border)">核对完整原始表 ↗</a>';
    el('cryptoNote').innerHTML =
      '<b>口径：</b>该币种全部在美上市现货 ETF 的「当日净申购 − 净赎回」合计，原始单位百万美元，本页折算为亿美元；'+
      '数据来自 <a href="https://farside.co.uk/btc/" target="_blank" rel="noopener" style="color:var(--blue)">Farside Investors</a>'+
      ' 公布的基金明细逐日汇总（<a href="https://farside.co.uk/bitcoin-etf-flow-all-data/" target="_blank" rel="noopener" '+
      'style="color:var(--blue)">核对完整原始表 ↗</a>）。<b>与宽基 ETF 份额不可直接比较</b>：'+
      '一是市场与交易时段不同（美股时段、T+1 结算），二是口径不同——宽基页是「交易所披露份额差分的市值估算」，'+
      '这里是基金申赎的官方统计。<b>柱 = 当日净流（正为净申购、负为净赎回），白线 = 所选区间内的累计净流（右轴）。</b>'+
      '仅作公开数据汇总，不构成投资建议。';
    var dts = ['btc','eth'].map(function(k){ return C[k] && C[k].as_of; }).filter(Boolean).sort();
    var cd = el('cryptoDate');
    if(cd) cd.textContent = dts.length ? dts[dts.length-1] : '—';
    var cs = el('csign');
    if(cs) cs.textContent = '数据来源：Farside Investors 现货 ETF 净流量与规模（经 kzgflow 发布快照）· 生成 '+
      (SNAP.generated_at||'—');
  }

  // ============ 页面级视图：宽基 ETF 份额 / 加密资产 ============
  function setView(v, silent){
    var hit = false;
    document.querySelectorAll('.view').forEach(function(p){
      var on = p.getAttribute('data-view') === v;
      p.classList.toggle('on', on);
      if(on) hit = true;
    });
    if(!hit) v = 'etf';
    var tb = el('viewTabs');
    if(tb) tb.querySelectorAll('.vtab').forEach(function(b){
      b.classList.toggle('on', b.getAttribute('data-view') === v);
    });
    // 隐藏容器里 clientWidth 为 0，切换后必须重算
    if(v === 'crypto') renderCrypto();
    else renderCharts();
    if(!silent) window.scrollTo(0, 0);
  }

  // ============ 长区间趋势：日度成交额 / 日度净流入（自绘 SVG，支持框选求和） ============
  var TR_IDX = '#e8890c';                       // 上证指数线（与柱的红绿区分开）
  var TR_CFG = {
    amt:{host:'svgAmt', box:'chartAmt', badge:'selAmt', key:'amt', label:'成交额', unit:'亿元', note:'amtNote'},
    net:{host:'svgNet', box:'chartNet', badge:'selNet', key:'net', label:'净流入', unit:'亿元', note:'netNote'}
  };
  var TR_WIN = {M1:23, M3:66, M6:130, Y1:250, Y3:750, ALL:1e9};
  var trSt = {amt:{win:'M6', sel:null}, net:{win:'M6', sel:null}};

  function trSlice(key){
    var T = SNAP.trend;
    if(!T || !T.dates || !T.dates.length) return null;
    var n = TR_WIN[trSt[key].win] || 1e9;
    var s = Math.max(0, T.dates.length - n);
    var vals = (T[key] || []).slice(s), idx = (T.idx || []).slice(s);
    var cum = [0], cnt = [0];
    for(var i=0;i<vals.length;i++){
      var v = vals[i], ok = (v !== null && v !== undefined);
      cum.push(cum[i] + (ok ? v : 0));
      cnt.push(cnt[i] + (ok ? 1 : 0));
    }
    return {dates:T.dates.slice(s), vals:vals, idx:idx, cum:cum, cnt:cnt};
  }

  function renderTrend(){ drawTrend('amt'); drawTrend('net'); }

  function drawTrend(key){
    var cfg = TR_CFG[key], box = el(cfg.box), host = el(cfg.host), bd = el(cfg.badge);
    if(!box || !host) return;
    var tip = box.querySelector('.chart-tip');
    var D = trSlice(key);
    if(!D || !D.dates.length){
      host.innerHTML = '<div class="chart-empty">暂无数据</div>';
      if(bd) bd.classList.remove('on');
      var nt0 = el(cfg.note); if(nt0) nt0.textContent = '';
      return;
    }
    var W = Math.round(box.clientWidth || 0);
    if(W < 120) return;                         // 视图被隐藏（宽 0），切回来再画
    var mob = W < 620;
    var H = mob ? 240 : 300;
    var pl = mob ? 46 : 60, pr = mob ? 48 : 66, pt = 30, pb = 26;
    var pw = W - pl - pr, ph = H - pt - pb;
    var n = D.dates.length, sx = pw / n;
    var bw = Math.max(1, Math.min(9, sx * 0.72));
    var vals = D.vals, i;

    // 左轴：成交额从 0 起；净流入上下对称，零轴居中
    var mx = 0, mn = 0;
    for(i=0;i<n;i++){ var v0 = vals[i]; if(v0===null||v0===undefined) continue; if(v0>mx) mx=v0; if(v0<mn) mn=v0; }
    var m, zeroY, yOf;
    if(key === 'net'){
      m = niceMax(Math.max(Math.abs(mx), Math.abs(mn)) || 1);
      zeroY = pt + ph/2;
      yOf = function(v){ return zeroY - v/m*(ph/2); };
    } else {
      m = niceMax(mx || 1);
      zeroY = pt + ph;
      yOf = function(v){ return pt + ph - v/m*ph; };
    }

    // 右轴：上证指数
    var imin = Infinity, imax = -Infinity;
    for(i=0;i<n;i++){ var q0 = D.idx[i]; if(q0===null||q0===undefined) continue; if(q0<imin) imin=q0; if(q0>imax) imax=q0; }
    var hasIdx = isFinite(imin) && imax > imin;
    if(hasIdx){ var pad = (imax - imin) * 0.08; imin -= pad; imax += pad; }
    function yIdx(v){ return pt + ph - (v - imin) / (imax - imin) * ph; }

    var g = '';
    // 左轴刻度
    var ticks = (key === 'net') ? [m, m/2, 0, -m/2, -m] : [m, m*0.75, m*0.5, m*0.25, 0];
    ticks.forEach(function(tv){
      var y = yOf(tv);
      g += '<line x1="'+pl+'" y1="'+y.toFixed(1)+'" x2="'+(W-pr)+'" y2="'+y.toFixed(1)+
           '" stroke="var(--grid)" stroke-width="1"/>'+
           '<text x="'+(pl-6)+'" y="'+(y+3.5).toFixed(1)+'" text-anchor="end" font-size="10.5" fill="var(--muted)">'+
           (tv===0 ? '0' : fmt(tv, Math.abs(m)<10?1:0))+'</text>';
    });
    if(hasIdx){
      for(var k2=0;k2<=3;k2++){
        var iv = imin + (imax - imin) * k2 / 3, yy = yIdx(iv);
        g += '<text x="'+(W-pr+7)+'" y="'+(yy+3.5).toFixed(1)+'" text-anchor="start" font-size="10.5" fill="'+TR_IDX+'">'+
             Math.round(iv).toLocaleString('en-US')+'</text>';
      }
    }
    // 轴名
    g += '<text x="'+(pl-6)+'" y="'+(pt-13)+'" text-anchor="end" font-size="10" fill="var(--muted)">亿元</text>'+
         '<text x="'+(W-2)+'" y="'+(pt-13)+'" text-anchor="end" font-size="10" fill="'+TR_IDX+'">上证指数（点）</text>';

    // 框选底色（先画，柱子压在上面）
    var band = '<g class="bandg" opacity="0">'+
      '<rect class="band" y="'+pt+'" height="'+ph+'" fill="rgba(240,178,42,.17)"/>'+
      '<line class="b0" y1="'+pt+'" y2="'+(pt+ph)+'" stroke="rgba(203,148,22,.65)" stroke-width="1"/>'+
      '<line class="b1" y1="'+pt+'" y2="'+(pt+ph)+'" stroke="rgba(203,148,22,.65)" stroke-width="1"/>'+
      '</g>';

    // 柱
    var bars = '';
    for(i=0;i<n;i++){
      var v = vals[i];
      if(v===null||v===undefined) continue;
      var cx = pl + sx*(i+0.5), y = yOf(v), hgt = Math.abs(y - zeroY);
      if(hgt < 0.8) hgt = 0.8;
      var top = (v >= 0) ? Math.min(y, zeroY) : zeroY;
      var col = (key === 'net') ? (v >= 0 ? 'var(--up)' : 'var(--down)') : 'var(--blue)';
      bars += '<rect x="'+(cx-bw/2).toFixed(1)+'" y="'+top.toFixed(1)+'" width="'+bw.toFixed(1)+
              '" height="'+hgt.toFixed(1)+'" fill="'+col+'"/>';
    }

    // 指数折线（缺值断开）
    var segs = [], cur = [];
    for(i=0;i<n;i++){
      var q = D.idx[i];
      if(q===null||q===undefined){ if(cur.length){ segs.push(cur); cur=[]; } continue; }
      cur.push([pl + sx*(i+0.5), yIdx(q)]);
    }
    if(cur.length) segs.push(cur);
    var line = '';
    segs.forEach(function(pts){
      if(pts.length === 1){
        line += '<circle cx="'+pts[0][0].toFixed(1)+'" cy="'+pts[0][1].toFixed(1)+'" r="1.6" fill="'+TR_IDX+'"/>';
        return;
      }
      var d = pts.map(function(p,j){ return (j ? 'L' : 'M') + p[0].toFixed(1) + ',' + p[1].toFixed(1); }).join(' ');
      line += '<path d="'+d+'" fill="none" stroke="'+TR_IDX+'" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round"/>';
    });

    // 横轴日期
    var big = D.dates[0].slice(0,4) !== D.dates[n-1].slice(0,4);
    var step = Math.max(1, Math.ceil(n / (mob ? 4 : 9)));
    var xl = '';
    for(i=0;i<n;i+=step){
      xl += '<text x="'+(pl + sx*(i+0.5)).toFixed(1)+'" y="'+(H-8)+'" text-anchor="middle" font-size="10.5" fill="var(--muted)">'+
            dAxis(D.dates[i], big)+'</text>';
    }

    host.innerHTML = '<svg viewBox="0 0 '+W+' '+H+'" width="100%" style="height:'+H+'px">'+
      g + band + bars + line + xl +
      '<rect class="ov" x="'+pl+'" y="'+pt+'" width="'+pw+'" height="'+ph+'" fill="transparent" style="cursor:crosshair"/>'+
      '<line class="xh" x1="0" y1="'+pt+'" x2="0" y2="'+(pt+ph)+'" stroke="var(--muted)" stroke-width="1" stroke-dasharray="3 3" opacity="0"/>'+
      '<text class="hint" x="'+(pl + pw/2).toFixed(1)+'" y="'+(pt-13)+'" text-anchor="middle" font-size="10" fill="var(--muted)" opacity=".65">'+
      '↔ 在顶部空白处横向拖动，框选区间看合计</text>'+
      '</svg>';

    var svg = host.querySelector('svg');
    var bandg = svg.querySelector('.bandg'), xh = svg.querySelector('.xh'),
        ov = svg.querySelector('.ov'), hint = svg.querySelector('.hint');
    var laneH = Math.max(28, ph * 0.22);
    var drag = null;

    function idxAt(px){
      var i = Math.floor((px - pl) / sx);
      return Math.max(0, Math.min(n-1, i));
    }
    function paintBand(){
      var s = trSt[key].sel;
      if(!s){ bandg.setAttribute('opacity','0'); if(hint) hint.setAttribute('opacity','.65'); return; }
      var x0 = pl + sx * s.i0, x1 = pl + sx * (s.i1 + 1);
      bandg.setAttribute('opacity','1');
      bandg.querySelector('.band').setAttribute('x', x0.toFixed(1));
      bandg.querySelector('.band').setAttribute('width', Math.max(1, x1-x0).toFixed(1));
      ['.b0','.b1'].forEach(function(sel, j){
        var ln = bandg.querySelector(sel), xx = (j ? x1 : x0).toFixed(1);
        ln.setAttribute('x1', xx); ln.setAttribute('x2', xx);
      });
      if(hint) hint.setAttribute('opacity','0');
    }
    function showSum(){
      var s = trSt[key].sel;
      if(!s || !bd) return;
      var sum = D.cum[s.i1+1] - D.cum[s.i0];
      var days = D.cnt[s.i1+1] - D.cnt[s.i0];
      var txt = (key === 'net')
        ? '<b class="'+cls(sum)+'">'+sgn(sum,1)+'</b>'
        : '<b>'+fmt(sum,1)+'</b>';
      bd.innerHTML = cfg.label + '合计 ' + txt + ' ' + cfg.unit + ' ｜ ' +
        D.dates[s.i0] + ' ~ ' + D.dates[s.i1] + '（' + days + ' 交易日）';
      bd.classList.add('on');
    }

    ov.addEventListener('mousedown', function(ev){
      var rc = box.getBoundingClientRect(), kk = W / (rc.width || W);
      var px = (ev.clientX - rc.left) * kk, py = (ev.clientY - rc.top) * kk;
      if(py > pt + laneH) return;               // 只有顶部空白区可框选
      ev.preventDefault();
      var i0 = idxAt(px);
      drag = {a:i0, b:i0, moved:false};
      trSt[key].sel = {i0:i0, i1:i0};
      paintBand();
      document.body.style.userSelect = 'none';
      document.addEventListener('mousemove', onMove);
      document.addEventListener('mouseup', onUp);
    });
    function onMove(ev){
      if(!drag) return;
      var rc = box.getBoundingClientRect(), kk = W / (rc.width || W);
      var i = idxAt((ev.clientX - rc.left) * kk);
      if(i !== drag.b) drag.moved = true;
      drag.b = i;
      trSt[key].sel = {i0: Math.min(drag.a, i), i1: Math.max(drag.a, i)};
      paintBand();
      showSum();
    }
    function onUp(){
      if(!drag) return;
      document.removeEventListener('mousemove', onMove);
      document.removeEventListener('mouseup', onUp);
      document.body.style.userSelect = '';
      var s = trSt[key].sel;
      if(!drag.moved || !s || s.i1 <= s.i0){
        trSt[key].sel = null; paintBand();
        if(bd) bd.classList.remove('on');
      } else {
        showSum();
      }
      drag = null;
    }

    ov.addEventListener('mousemove', function(ev){
      if(drag) return;
      var rc = box.getBoundingClientRect(), kk = W / (rc.width || W);
      var px = (ev.clientX - rc.left) * kk;
      var i = idxAt(px), cx = pl + sx * (i + 0.5);
      xh.setAttribute('x1', cx.toFixed(1)); xh.setAttribute('x2', cx.toFixed(1));
      xh.setAttribute('opacity','.4');
      var v = vals[i], q = D.idx[i];
      var html = '<b>' + D.dates[i] + '</b><br>' + cfg.label + ' <b>' +
        ((v===null||v===undefined) ? '—' : sgn(v,1)) + '</b> 亿元' +
        ((q===null||q===undefined) ? '' : '<br>上证指数 ' + fmt(q,2));
      tipShow(box, tip, html, ev.clientX - rc.left, ev.clientY - rc.top);
    });
    ov.addEventListener('mouseleave', function(){
      if(drag) return;
      tip.style.display = 'none';
      xh.setAttribute('opacity','0');
    });

    paintBand();
    if(trSt[key].sel) showSum(); else if(bd) bd.classList.remove('on');

    var nt = el(cfg.note);
    if(nt){
      var d0 = D.dates[0], d1 = D.dates[n-1];
      nt.innerHTML = (key === 'net')
        ? '<b>口径：</b>净流入 = Σ（当日份额 − 上一可得份额）× 当日收盘价，正值净申购、负值净赎回，<b>不含二级市场买卖</b>；'+
          '份额由交易所收盘后披露，最新一天可能暂缺。区间 '+d0+' ~ '+d1+'，共 '+n+' 个交易日。'+
          '在图表顶部空白处横向拖动可框选任意区间，右上角显示该区间合计。'
        : '<b>口径：</b>池内 20 只宽基 ETF 的当日成交额加总（日 K 行情，亿元）；橙线为上证综指收盘点位（右轴）。'+
          '区间 '+d0+' ~ '+d1+'，共 '+n+' 个交易日。在图表顶部空白处横向拖动可框选任意区间，右上角显示该区间成交额合计。';
    }
  }

  // ============ 份额走势（Plotly） ============
  var st = {range:'M6', mode:'ABS', index:true, hidden:{}, focus:null, cat:'', preview:null};
  // 单位为「交易日」，不是自然日：一月按 21 日、一年按 250 日折算
  // （近1周/近2周已按需求移除：样本点太少，20 条线在 5~10 个点上几乎不可读）
  var RLEN = {M1:21, M3:63, M6:126, Y1:250, Y2:500, Y3:750, ALL:1e9};

  function startIdx(){
    var n = Math.min(RLEN[st.range] || 126, SNAP.dates.length);
    return Math.max(0, SNAP.dates.length - n);
  }
  function catCodes(){
    // 当前「种类」（跟踪指数）下的全部标的；st.cat 为空 = 全部 20 只
    if(!st.cat) return CODES.slice();
    return CODES.filter(function(c){ return byCode[c] && byCode[c].index === st.cat; });
  }
  function activeCodes(){
    // 未勾选标的的悬停预览：只画这一只（不叠加上证指数）
    if(st.preview) return [st.preview];
    // 聚焦单只时只画这一条（上证指数由 chartData 单独叠加）
    if(st.focus) return [st.focus];
    return catCodes().filter(function(c){ return !st.hidden[c]; });
  }

  function chartData(){
    var s = startIdx(), xs = SNAP.dates.slice(s), out = [];
    activeCodes().forEach(function(c){
      var row = {}, y;
      y = xs.map(function(d){
        var v = (SNAP.shares[d] || {})[c];
        return (v===undefined||v===null) ? null : v;
      });
      if(st.mode==='BASE100'){
        var base = null;
        for(var k=0;k<y.length;k++){ if(y[k]!==null){ base = y[k]; break; } }
        if(base) y = y.map(function(v){ return v===null?null:v/base*100; });
      }
      out.push({
        x: xs, y: y, name: byCode[c].name, type: 'scatter', mode: 'lines',
        line: {color: COLOR[c], width: st.preview===c ? 2.4 : 1.7},
        connectgaps: true, yaxis: 'y',
        hovertemplate: '<b>'+byCode[c].name+'</b><br>%{x}<br>%{y:.2f}<extra></extra>'
      });
    });
    if(!st.preview && st.mode!=='LOG' && st.index && SNAP.index && Object.keys(SNAP.index).length){
      var iy = xs.map(function(d){
        var v = SNAP.index[d];
        return (v===undefined||v===null) ? null : v;
      });
      if(st.mode==='BASE100'){
        var b2 = null;
        for(var j=0;j<iy.length;j++){ if(iy[j]!==null){ b2 = iy[j]; break; } }
        if(b2) iy = iy.map(function(v){ return v===null?null:v/b2*100; });
      }
      out.push({
        x: xs, y: iy, name: '上证指数', type: 'scatter', mode: 'lines',
        line: {color: 'var(--red)', width: 2.2},
        connectgaps: true, yaxis: (st.mode==='ABS' ? 'y2' : 'y'),
        hovertemplate: '<b>上证指数</b><br>%{x}<br>%{y:.2f}<extra></extra>'
      });
    }
    return out;
  }

  function cssVar(name, fallback){
    var v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return v || fallback;
  }

  function tickVals(){
    var s = startIdx(), n = SNAP.dates.length - s, vals = [], text = [];
    var step = Math.max(1, Math.ceil(n/8));
    var d0 = SNAP.dates[s] || '', d1 = SNAP.dates[SNAP.dates.length-1] || '';
    // 「全部」区间现在从 2023 年初起跨了 4 年，只写 MM-DD 会出现多个 01-03 无法分辨，
    // 因此跨年时改用 YY/MM（与上方日度成交额/净流入图的刻度格式保持一致）。
    var multiYear = d0.slice(0,4) !== d1.slice(0,4);
    var fmt = function(d){ return multiYear ? d.slice(2,4)+'/'+d.slice(5,7) : d.slice(5); };
    for(var i=0;i<n;i+=step){
      var d = SNAP.dates[s+i];
      vals.push(d);
      text.push(fmt(d));
    }
    // 右端补一个刻度，否则最长区间的末尾日期在轴上不可见
    if(n > 0 && vals[vals.length-1] !== d1){
      vals.push(d1);
      text.push(fmt(d1));
    }
    return {vals:vals, text:text};
  }

  function layoutConfig(){
    var grid = cssVar('--grid','#eef2f7'), border = cssVar('--border','#e2e7ee'),
        muted = cssVar('--muted','#65707e'), red = cssVar('--red','#cf3b2e');
    var hasIdx = !st.preview && !!(st.index && SNAP.index && Object.keys(SNAP.index).length);
    return {
      margin: {t: 12, r: (st.mode==='ABS' && hasIdx) ? 66 : 22, b: 40, l: 60},
      paper_bgcolor: 'rgba(0,0,0,0)', plot_bgcolor: 'rgba(0,0,0,0)',
      showlegend: false, hovermode: false, dragmode: 'pan',
      font: {size: 11, color: muted},
      xaxis: {
        type: 'category', tickfont: {size: 10.5, color: muted}, gridcolor: grid,
        linecolor: border, zeroline: false, showspikes: false, ticks: '',
        tickmode: 'array', tickvals: tickVals().vals, ticktext: tickVals().text
      },
      yaxis: {
        type: st.mode==='LOG' ? 'log' : 'linear',
        tickfont: {size: 10.5, color: muted}, gridcolor: grid, linecolor: border,
        zeroline: false, ticks: '', separatethousands: true,
        title: {text: st.mode==='BASE100' ? '区间指数' : (st.mode==='LOG' ? '亿份（对数）' : '亿份'),
                font: {size: 10.5, color: muted}, standoff: 6}
      },
      yaxis2: {
        overlaying: 'y', side: 'right', visible: (st.mode==='ABS' && hasIdx),
        tickfont: {size: 10.5, color: red}, gridcolor: 'rgba(0,0,0,0)',
        zeroline: false, ticks: ''
      }
    };
  }

  var _layer = null, _raf = 0;

  function ensureLayer(gd){
    if(_layer && gd.contains(_layer) && _layer.parentNode === gd) return _layer;
    if(getComputedStyle(gd).position === 'static') gd.style.position = 'relative';
    gd.querySelectorAll('.etf-cross').forEach(function(n){ n.remove(); });
    var l = document.createElement('div');
    l.className = 'etf-cross';
    l.innerHTML = '<div class="v"></div><div class="h"></div><div class="dots"></div>'+
                  '<div class="dt"></div><div class="vv"></div>';
    gd.appendChild(l);
    _layer = l;
    return l;
  }

  function hideCross(){
    if(_layer) _layer.style.opacity = '0';
    var ro = document.querySelector('.readout');
    if(ro) ro.style.display = 'none';
  }

  // 一律用 Plotly 自己的坐标变换换算：category 轴的实际 range 未必是 [-0.5, n-0.5]
  // （实测是 [0, n-1]，手算 (i+0.5)/n 会在两端各偏 2px），且用户拖拽平移后
  // 手算「全区间线性映射」会整段错位，只有 p2l/l2p 才跟着当前 range 走。
  function nearestIdx(gd, px){
    var fl = gd._fullLayout, ax = fl && fl.xaxis;
    var n = SNAP.dates.length - startIdx();
    if(!ax || n <= 0) return -1;
    var i = Math.round(ax.p2l(px - ax._offset));
    if(!isFinite(i)) return -1;
    return Math.max(0, Math.min(n-1, i));
  }

  // 在各条线对应的日期上打点，让「十字线落点」和「实际数据点」一眼对得上
  function crossDots(gd, xPix, i){
    var html = '';
    (gd._fullData || []).forEach(function(t){
      if(!t || t.type !== 'scatter' || !t.y) return;
      var v = t.y[i];
      if(v === null || v === undefined) return;
      var ay = (t.yaxis === 'y2') ? gd._fullLayout.yaxis2 : gd._fullLayout.yaxis;
      if(!ay || !ay._length) return;
      var yp = ay._offset + ay.d2p(v);
      if(!isFinite(yp) || yp < ay._offset - 1 || yp > ay._offset + ay._length + 1) return;
      var col = (t.line && t.line.color) || (t.marker && t.marker.color) || '#888';
      html += '<i class="dot" style="left:'+(xPix-3.5)+'px;top:'+(yp-3.5)+'px;background:'+col+'"></i>';
    });
    return html;
  }

  function showCross(gd, px, py){
    var fl = gd._fullLayout;
    if(!fl || !fl._size) return;
    var size = fl._size, n = SNAP.dates.length - startIdx();
    if(px < size.l-2 || px > size.l+size.w+2 || py < size.t-2 || py > size.t+size.h+2){ hideCross(); return; }
    var i = nearestIdx(gd, px);
    if(i < 0){ hideCross(); return; }
    var ax = fl.xaxis;
    var xPix = ax._offset + ax.l2p(i);
    var layer = ensureLayer(gd);
    var v = layer.querySelector('.v'), h = layer.querySelector('.h'),
        dt = layer.querySelector('.dt'), vv = layer.querySelector('.vv'),
        dd = layer.querySelector('.dots');
    v.style.cssText = 'position:absolute;width:1px;left:'+Math.round(xPix)+'px;top:'+size.t+'px;height:'+size.h+'px;background:var(--muted);opacity:.6';
    h.style.cssText = 'position:absolute;height:1px;top:'+Math.round(py)+'px;left:'+size.l+'px;width:'+size.w+'px;background:var(--muted);opacity:.3';
    if(dd) dd.innerHTML = crossDots(gd, xPix, i);

    var dateStr = SNAP.dates[startIdx()+i];
    dt.textContent = dateStr + ' ' + weekday(dateStr);
    var tx = Math.max(size.l+52, Math.min(size.l+size.w-52, xPix));
    dt.style.cssText = 'position:absolute;transform:translate(-50%,0);top:'+(size.t+size.h+22)+'px;left:'+tx+'px;'+
      'padding:2px 7px;border-radius:5px;background:var(--text);color:var(--surface);font-size:10.5px;white-space:nowrap';

    // 右轴（或左轴）光标高度读数：同样交给 Plotly 的 p2d，对数轴也自动正确
    var ya = (st.mode==='ABS' && fl.yaxis2 && fl.yaxis2.visible) ? fl.yaxis2 : fl.yaxis;
    var val = ya.p2d(py - (ya._offset || 0));
    if(!isFinite(val)) val = 0;
    vv.textContent = (ya === fl.yaxis2) ? fmt(val,0) : fmt(val, st.mode==='ABS'?1:1);
    var right = (ya === fl.yaxis2);
    vv.style.cssText = 'position:absolute;top:'+Math.round(py-9)+'px;right:2px;padding:2px 6px;border-radius:5px;'+
      'background:'+(right?'var(--red)':'var(--text)')+';color:#fff;font-size:10.5px;white-space:nowrap';
    layer.style.opacity = '1';

    // 读数面板
    renderReadout(gd, startIdx()+i, px, py, size, i, n);
  }

  function renderReadout(gd, di, px, py, size, i, n){
    var ro = document.querySelector('.readout');
    if(!ro){
      ro = document.createElement('div');
      ro.className = 'readout';
      gd.appendChild(ro);
    }
    var rows = [];
    activeCodes().forEach(function(c){
      var v = (SNAP.shares[SNAP.dates[di]] || {})[c];
      if(v===undefined || v===null) return;
      var prev = null;
      for(var k=di-1;k>=0;k--){
        var p = (SNAP.shares[SNAP.dates[k]] || {})[c];
        if(p!==undefined && p!==null){ prev = p; break; }
      }
      rows.push({c:c, v:v, d:(prev===null?null:v-prev)});
    });
    if(!rows.length){ ro.style.display='none'; return; }
    rows.sort(function(a,b){ return b.v-a.v; });
    var html = '<div class="rhead"><span>'+(SNAP.dates[di]||'')+'</span><em>'+
      (st.mode==='ABS'?'亿份':'区间指数')+'</em></div>';
    var rowHtml = rows.map(function(r){
      return '<div class="rrow"><span class="rd" style="background:'+COLOR[r.c]+'"></span>'+
        '<span class="rn">'+byCode[r.c].name.replace('ETF','')+'</span>'+
        '<span class="rv">'+fmt(r.v,1)+'</span></div>';
    });
    if(rowHtml.length > 12){
      var half = Math.ceil(rowHtml.length/2);
      html += '<div class="rgrid"><div class="rcol">'+rowHtml.slice(0,half).join('')+
        '</div><div class="rcol">'+rowHtml.slice(half).join('')+'</div></div>';
      ro.className = 'readout wide';
    }else{
      html += rowHtml.join('');
      ro.className = 'readout';
    }
    ro.innerHTML = html;
    ro.style.display = 'block';
    ro.style.pointerEvents = 'none';

    var boxW = gd.clientWidth, panelW = ro.offsetWidth || 160, panelH = ro.offsetHeight || 120;
    var left = (px + 18 + panelW > boxW) ? (px - panelW - 18) : (px + 18);
    ro.style.left = Math.max(4, left) + 'px';
    var top = (py === undefined) ? (size.t+6) : (py - panelH/2);
    ro.style.top = Math.max(size.t+4, Math.min(size.t+size.h-panelH-4, top)) + 'px';
  }

  function drawChart(){
    var gd = el('chart');
    if(typeof Plotly === 'undefined'){
      gd.innerHTML = '<div class="chart-empty">图表组件加载失败，请检查网络后刷新</div>';
      return;
    }
    _layer = null;
    var idxBox = el('idxToggle');
    if(idxBox){
      idxBox.disabled = (st.mode==='LOG');
      idxBox.parentNode.style.opacity = (st.mode==='LOG') ? '.45' : '1';
    }
    // 份额日期与行情日期不一致 = 交易所当日份额还没发布，明确标出来，
    // 否则用户只会看到「线画到昨天」，误以为是抓取坏了
    var asof = el('shareAsOf');
    if(asof){
      var sd = SNAP.shares_date || '', td = SNAP.trade_date || '';
      var lag = !!(sd && td && sd < td);
      asof.className = 'pwait' + (lag ? ' lag' : '');
      asof.textContent = sd ? ('截至 ' + sd + (lag ? ' · 今日待发布' : '')) : '';
      asof.title = lag
        ? ('行情已更新到 ' + td + '，但交易所当日份额数据尚未发布（通常在收盘后 21:00 前后），'+
           '线暂时画到 ' + sd + '；数据一发布，下次构建会自动补上。')
        : ('份额数据日期 ' + sd);
    }
    var modeHint = st.mode==='ABS'
      ? '左轴：亿份 · 右轴：上证指数点位 · 悬停看当日各只份额 · 右上角下拉可只看某一只'
      : (st.mode==='LOG' ? '左轴：亿份（对数坐标）· 规模差 100 倍时也能看清小份额标的'
                         : '所有序列以所选区间首个有效值归一为 100');
    var catHint = st.cat ? ('种类：'+st.cat+'（'+catCodes().length+' 只）· ') : '';
    el('chartNote').textContent = st.focus
      ? '聚焦 '+byCode[st.focus].name+'（'+st.focus+'）· 仅显示该只与上证指数 · 下拉可切回全部标的'
      : (st.preview
          ? '预览 '+byCode[st.preview].name+'（'+st.preview+'）· 该标的当前未勾选，仅显示它的走势 · 移开鼠标恢复'
          : (catHint + modeHint));
    var cfg = {responsive:true, displayModeBar:false, scrollZoom:false, doubleClick:'reset'};
    Plotly.react('chart', chartData(), layoutConfig(), cfg).then(function(g){
      bindCross(g);
    }).catch(function(){});
  }

  function bindCross(gd){
    if(gd._etfCrossBound) return;
    gd._etfCrossBound = true;
    gd.addEventListener('mousemove', function(ev){
      var r = gd.getBoundingClientRect();
      var px = ev.clientX - r.left, py = ev.clientY - r.top;
      if(_raf) cancelAnimationFrame(_raf);
      _raf = requestAnimationFrame(function(){ _raf = 0; showCross(gd, px, py); });
    });
    gd.addEventListener('mouseleave', hideCross);
    gd.addEventListener('touchstart', function(ev){
      if(!ev.touches || !ev.touches.length) return;
      var r = gd.getBoundingClientRect();
      showCross(gd, ev.touches[0].clientX - r.left, ev.touches[0].clientY - r.top);
    }, {passive:true});
  }

  // ============ 标的开关 ============
  // 未勾选标的的悬停预览：鼠标移到 off 状态的 chip 上时，临时只画这一只的走势；
  // 移开后恢复原图（不改变 st.hidden，不影响已勾选状态）
  function setPreview(code){
    if(code && !st.hidden[code]) code = null;
    code = code || null;
    if(st.preview === code) return;
    st.preview = code;
    var box = el('chips');
    if(box){
      box.querySelectorAll('.chip').forEach(function(b){
        b.classList.toggle('preview', !!st.preview && b.getAttribute('data-c') === st.preview);
      });
    }
    drawChart();
  }

  function setFocus(code){
    st.preview = null;
    st.focus = code || null;
    // 聚焦的标的若不在当前种类里，把种类同步过去，避免下拉与种类筛选显示不一致
    if(st.focus && byCode[st.focus] && st.cat && byCode[st.focus].index !== st.cat){
      st.cat = byCode[st.focus].index || '';
      var cs = el('catSel');
      if(cs) cs.value = st.cat;
    }
    try{
      if(st.focus) localStorage.setItem('etf.focus', st.focus);
      else localStorage.removeItem('etf.focus');
    }catch(e){}
    var s = el('focusSel');
    if(s) s.value = st.focus || '';
    renderChips(); drawChart();
  }

  function initFocusSel(){
    var s = el('focusSel');
    if(!s) return;
    var opts = ['<option value="">全部标的（'+CODES.length+' 只）</option>'];
    ITEMS.forEach(function(it){
      opts.push('<option value="'+it.code+'">'+it.name+' · '+it.code+'</option>');
    });
    s.innerHTML = opts.join('');
    var saved = null;
    try{ saved = localStorage.getItem('etf.focus'); }catch(e){}
    if(saved && byCode[saved]) st.focus = saved;
    s.value = st.focus || '';
    s.addEventListener('change', function(){ setFocus(this.value || null); });
  }

  // ============ 种类筛选（按跟踪指数：沪深300 / 中证500 / 科创50 / 创业板指…） ============
  function setCat(cat){
    st.cat = cat || '';
    st.preview = null;
    // 切换种类时退出不在该种类的聚焦，并恢复该种类下全部标的可见
    if(st.focus && st.cat && byCode[st.focus] && byCode[st.focus].index !== st.cat){
      st.focus = null;
      try{ localStorage.removeItem('etf.focus'); }catch(e){}
      var fs = el('focusSel');
      if(fs) fs.value = '';
    }
    st.hidden = {};
    renderChips(); drawChart();
  }

  function initCatSel(){
    var s = el('catSel');
    if(!s) return;
    var seen = {}, cats = [];
    ITEMS.forEach(function(it){
      var k = it.index || '';
      if(!k) return;
      if(!seen[k]){ seen[k] = 0; cats.push(k); }
      seen[k]++;
    });
    // 按标的数降序，数量相同保持名单顺序
    cats = cats.map(function(k, i){ return {k:k, n:seen[k], i:i}; })
      .sort(function(a, b){ return b.n - a.n || a.i - b.i; })
      .map(function(o){ return o.k; });
    var opts = ['<option value="">全部种类（'+ITEMS.length+' 只）</option>'];
    cats.forEach(function(k){
      opts.push('<option value="'+k+'">'+k+'（'+seen[k]+' 只）</option>');
    });
    s.innerHTML = opts.join('');
    s.value = st.cat || '';
    s.addEventListener('change', function(){ setCat(this.value || ''); });
  }

  function renderChips(){
    var box = el('chips');
    var scope = catCodes();
    var html = scope.map(function(code){
      var it = byCode[code];
      var off = st.hidden[code];
      var cls = 'chip ' + (off ? 'off' : 'on');
      if(st.focus) cls += (st.focus===it.code ? ' focus' : ' dim');
      return '<button class="'+cls+'" data-c="'+it.code+'">'+
        '<span class="cd" style="background:'+COLOR[it.code]+'"></span>'+it.name+'</button>';
    }).join('');
    // 全选按钮：作用域（当前种类）内已全部显示 → 再点即「全不选」；否则点一下「全选」
    var allShown = scope.length > 0 && scope.every(function(c){ return !st.hidden[c]; });
    var btnLabel = st.focus ? '返回全部' : (allShown ? '全不选' : '全选');
    html += '<button class="chipall" id="chipAll" title="点击一次全选，再点一次全部不选（仅保留上证指数）">'+btnLabel+'</button>';
    box.innerHTML = html;
    box.querySelectorAll('.chip').forEach(function(b){
      b.addEventListener('click', function(){
        var c = b.getAttribute('data-c');
        st.preview = null;
        // 聚焦状态下点别的标的就是换聚焦对象，点自己则退出
        if(st.focus){ setFocus(st.focus===c ? null : c); return; }
        st.hidden[c] = !st.hidden[c];
        renderChips(); drawChart();
      });
      // 已勾选的标的：悬停点亮该条、其余淡化；
      // 未勾选的标的：悬停临时单独显示它的走势（预览），移开恢复
      b.addEventListener('mouseenter', function(){
        if(st.focus) return;
        var c = b.getAttribute('data-c');
        if(st.hidden[c]) setPreview(c); else highlight(c);
      });
      b.addEventListener('mouseleave', function(){
        if(st.focus) return;
        var c = b.getAttribute('data-c');
        if(st.preview === c) setPreview(null); else highlight(null);
      });
    });
    var all = el('chipAll');
    if(all) all.addEventListener('click', function(){
      st.preview = null;
      if(st.focus){ st.hidden = {}; setFocus(null); return; }
      var cur = catCodes();
      var allOn = cur.length > 0 && cur.every(function(c){ return !st.hidden[c]; });
      // 全选 / 全不选 互切：全不选时只留下上证指数（由 #idxToggle 控制）
      cur.forEach(function(c){
        if(allOn) st.hidden[c] = true; else delete st.hidden[c];
      });
      renderChips(); drawChart();
    });
  }

  function highlight(code){
    var gd = el('chart');
    if(!gd || !gd.data) return;
    var target = code ? byCode[code].name : null;
    var op = gd.data.map(function(t){ return (target===null || t.name===target) ? 1 : 0.10; });
    try{ Plotly.restyle(gd, {opacity: op}); }catch(e){}
  }

  // ============ 明细表 ============
  var sortKey = 'huijin', sortDir = -1;

  function spark(hist){
    if(!hist || !hist.length) return '<span class="muted">—</span>';
    var mx = Math.max.apply(null, hist) || 1, w = 92, h = 24, bw = w/hist.length;
    var bars = hist.map(function(v,i){
      var bh = Math.max(1.2, v/mx*h);
      var last = (i === hist.length-1);
      return '<rect x="'+(i*bw).toFixed(1)+'" y="'+(h-bh).toFixed(1)+'" width="'+Math.max(1.2,bw-1).toFixed(1)+
        '" height="'+bh.toFixed(1)+'" rx=".6" fill="'+(last?'var(--up)':'var(--muted)')+'" fill-opacity="'+(last?1:.28)+'"/>';
    }).join('');
    return '<svg width="'+w+'" height="'+h+'" viewBox="0 0 '+w+' '+h+'" style="vertical-align:middle">'+bars+'</svg>';
  }

  function cmpFn(a,b){
    var k = sortKey;
    if(k==='name') return a.name.localeCompare(b.name,'zh-CN') * sortDir;
    if(k==='index') return a.index.localeCompare(b.index,'zh-CN') * sortDir;
    var va = a[k], vb = b[k];
    if(k==='huijin'){ va = va || 0; vb = vb || 0; }
    va = (va===null||va===undefined) ? -1e18 : va;
    vb = (vb===null||vb===undefined) ? -1e18 : vb;
    if(va === vb) return b.mktcap - a.mktcap;
    return (va - vb) * sortDir;
  }

  function renderTable(){
    var q = (el('q').value || '').trim().toLowerCase();
    var rows = ITEMS.filter(function(it){
      if(!q) return true;
      return (it.code + it.name + it.index).toLowerCase().indexOf(q) >= 0;
    });
    rows = rows.slice().sort(cmpFn);

    var html = '';
    rows.forEach(function(it){
      var ratio = it.ratio, rb = Math.min(100, (ratio || 0)/2*100);
      var rcls = ratio>=1.8 ? 'hot' : (ratio>=1.3 ? 'warm' : '');
      var deltaTxt = '';
      if(it.shares===null || it.shares===undefined){
        deltaTxt = '<div class="sub muted">待采集</div>';
      } else if(it.delta===null || it.delta===undefined){
        deltaTxt = '<div class="sub muted">份额 '+(SNAP.shares_date||'—')+'</div>';
      } else if(Math.abs(it.delta) < 0.005){
        deltaTxt = '<div class="sub muted">较上日 持平</div>';
      } else {
        deltaTxt = '<div class="sub num '+cls(it.delta)+'">较上日 '+sgn(it.delta,2)+' 亿份</div>';
      }
      html += '<tr>'+
        '<td><div class="etfname">'+it.name+'<span class="mkt">'+(it.market==='SSE'?'沪':'深')+'</span></div>'+
          '<div class="etfcode">'+it.code+'</div></td>'+
        '<td class="muted">'+it.index+'</td>'+
        '<td class="num">'+fmt(it.mktcap,1)+'</td>'+
        '<td class="num" style="font-weight:700">'+fmt(it.amount,2)+'</td>'+
        '<td><div class="num '+(ratio>=1.8?'up':'')+'" style="font-weight:700">'+
          (ratio===null?'—':fmt(ratio,2)+'×')+'</div>'+
          '<div class="rbar"><span class="'+rcls+'" style="width:'+rb.toFixed(1)+'%"></span></div></td>'+
        '<td class="num '+cls(it.net)+'" style="font-weight:700">'+sgn(it.net,2)+'</td>'+
        '<td class="num '+cls(it.pct)+'" style="font-weight:700">'+(it.pct===null?'—':sgn(it.pct,2)+'%')+'</td>'+
        '<td><div class="num">'+fmt(it.shares,1)+'</div>'+deltaTxt+'</td>'+
        '<td>'+spark(it.hist)+'</td>'+
        '<td class="num '+(it.huijin?'':'muted')+'">'+(it.huijin?fmt(it.huijin,1):'—')+'</td>'+
      '</tr>';
    });

    var sums = {amt:0, base:0, net:0, delta:0, hasNet:false, n:0, cap:0, sh:0, hj:0};
    rows.forEach(function(it){
      if(it.amount){ sums.amt += it.amount; sums.n++; }
      if(it.avg20) sums.base += it.avg20;
      if(it.net!==null && it.net!==undefined){ sums.net += it.net; sums.hasNet = true; }
      if(it.delta!==null && it.delta!==undefined) sums.delta += it.delta;
      if(it.mktcap) sums.cap += it.mktcap;
      if(it.shares) sums.sh += it.shares;
      if(it.huijin) sums.hj += it.huijin;
    });
    // 合计行与筛选结果对齐（搜索「科创」时不能还显示全池汇金）
    html += '<tr class="total"><td>合计</td><td class="muted">'+rows.length+' 只</td>'+
      '<td class="num">'+(sums.cap?fmt(sums.cap,1):'—')+'</td>'+
      '<td class="num">'+fmt(sums.amt,2)+'</td>'+
      '<td class="num">'+(sums.base?fmt(sums.amt/sums.base,2)+'×':'—')+'</td>'+
      '<td class="num '+cls(sums.net)+'">'+(sums.hasNet?sgn(sums.net,2):'—')+'</td>'+
      '<td class="muted">—</td>'+
      '<td><div class="num">'+(sums.sh?fmt(sums.sh,1):'—')+'</div>'+
        '<div class="sub num '+cls(sums.delta)+'">较上日 '+sgn(sums.delta,1)+' 亿份</div></td>'+
      '<td class="muted">—</td><td class="num">'+(sums.hj?fmt(sums.hj,1):'—')+'</td></tr>';

    el('tbody').innerHTML = html;
    el('tableMeta').textContent = (SNAP.trade_date||'—') + ' 收盘 · 份额至 ' + (SNAP.shares_date||'—') +
      (SNAP.flow_date ? ' · 主动净买入 ' + SNAP.flow_date : '') +
      ' · 点击表头或右上角切换排序';
    document.querySelectorAll('thead th').forEach(function(th){
      th.classList.remove('sorted');
      var b = th.querySelector('button');
      if(b && b.getAttribute('data-k') === sortKey) th.classList.add('sorted');
    });
  }

  // ============ 绑定 ============
  function bindSeg(id, key, after){
    el(id).querySelectorAll('button').forEach(function(b){
      b.addEventListener('click', function(){
        el(id).querySelectorAll('button').forEach(function(x){ x.classList.remove('active'); });
        b.classList.add('active');
        st[key] = b.getAttribute('data-v');
        after();
      });
    });
  }

  function bindAll(){
    ['rngDelta','rngIndex'].forEach(function(id){
      var box = el(id);
      box.querySelectorAll('button').forEach(function(b){
        b.addEventListener('click', function(){
          box.querySelectorAll('button').forEach(function(x){ x.classList.remove('on'); });
          b.classList.add('on');
          RANGE[box.getAttribute('data-target')] = +b.getAttribute('data-n');
          renderCharts();
        });
      });
    });
    bindSeg('rangeCtrl','range',drawChart);
    bindSeg('modeCtrl','mode',drawChart);
    el('idxToggle').addEventListener('change', function(){ st.index = this.checked; drawChart(); });
    el('sortSel').addEventListener('change', function(){ sortKey = this.value; sortDir = -1; renderTable(); });
    el('q').addEventListener('input', renderTable);
    document.querySelectorAll('thead th button').forEach(function(b){
      b.addEventListener('click', function(){
        var k = b.getAttribute('data-k');
        if(sortKey === k){ sortDir = -sortDir; }
        else { sortKey = k; sortDir = (k==='name'||k==='index') ? 1 : -1; }
        var sel = el('sortSel');
        if(['huijin','amount','ratio','net','mktcap'].indexOf(k) >= 0) sel.value = k;
        renderTable();
      });
    });
    var timer = null;
    // 长区间趋势图的区间切换（近1月 ~ 全部）
    [['rngAmt','amt'], ['rngNet','net']].forEach(function(pair){
      var rb = el(pair[0]);
      if(!rb) return;
      rb.querySelectorAll('button').forEach(function(b){
        b.addEventListener('click', function(){
          trSt[pair[1]].win = b.getAttribute('data-n');
          trSt[pair[1]].sel = null;
          rb.querySelectorAll('button').forEach(function(x){ x.classList.toggle('on', x === b); });
          drawTrend(pair[1]);
        });
      });
    });
    window.addEventListener('resize', function(){
      clearTimeout(timer);
      timer = setTimeout(function(){ renderCharts(); renderCrypto(); }, 180);
    });
    // 页面级视图切换（宽基 ETF 份额 / 加密资产）
    var vtBox = el('viewTabs');
    if(vtBox) vtBox.querySelectorAll('.vtab').forEach(function(b){
      b.addEventListener('click', function(){ setView(b.getAttribute('data-view')); });
    });
    if(location.hash === '#crypto') setView('crypto', true);
    // 加密区块区间切换
    var crBox = el('crRange');
    if(crBox) crBox.querySelectorAll('button').forEach(function(b){
      b.addEventListener('click', function(){
        crWin = parseInt(b.getAttribute('data-n'), 10) || 0;
        crBox.querySelectorAll('button').forEach(function(x){ x.classList.remove('on'); });
        b.classList.add('on');
        renderCrypto();
      });
    });
  }

  // 主题切换后的重绘入口（由 DUAL_THEME_TAIL 调用）。这些函数都封在本 IIFE 内，
  // 外部无法直接调用，只能显式登记；每次重绘都会重新读取 --grid/--border/--muted，
  // 否则 Plotly / SVG 会把深色主题下的网格色一直留在浅色背景上。
  (window.__dualRedraw = window.__dualRedraw || []).push(function(){
    try { renderCharts(); } catch (e) {}   // 成交额 / 净流入 自绘 SVG
    try { drawChart(); } catch (e) {}      // 份额走势 Plotly
    try { renderCrypto(); } catch (e) {}   // 加密资产卡片与 SVG
  });

  renderVerdict();
  renderCharts();
  initFocusSel();
  initCatSel();
  renderChips();
  renderTable();
  renderCrypto();
  bindAll();
  initUpdate();
  drawChart();

  // 容器宽度变化（隐藏/显示 iframe）后重画，保证 SVG 与 Plotly 都不失真
  if(window.ResizeObserver){
    var w0 = el('chartDelta').clientWidth;
    new ResizeObserver(function(){
      var w1 = el('chartDelta').clientWidth;
      if(Math.abs(w1-w0) > 40){ w0 = w1; renderCharts(); }
    }).observe(el('chartDelta'));
  }
})();
</script>
__DUAL_THEME_TAIL__
</body>
</html>
"""


def generate_html(snapshot, output_path, completed=True):
    """把快照渲染成单文件看板（数据一次性内嵌，双击即可打开）。"""
    import json as _json

    snap_json = (
        _json.dumps(snapshot, ensure_ascii=False, separators=(',', ':'))
        .replace('</', '<\\/')
    )
    html = (
        HTML_TEMPLATE
        .replace('__SNAP_JSON__', snap_json)
        .replace('__DUAL_THEME_JS__', DUAL_THEME_JS)
        .replace('__DUAL_THEME_CSS__', DUAL_THEME_CSS)
        .replace('__DUAL_THEME_TAIL__', DUAL_THEME_TAIL)
    )
    out_dir = os.path.dirname(output_path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(output_path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(html)
    items = snapshot.get('items') or []
    print(f'✅ 看板已生成：{output_path}（{len(html):,} 字符 · {len(items)} 只 ETF · '
          f'份额至 {snapshot.get("shares_date", "—")}）')
    return output_path


def main():
    print('=' * 60)
    print('  沪深两市宽基 ETF 份额监控')
    print('=' * 60)

    try:
        proxy_url = read_exchange_proxy()
    except ValueError as e:
        print(f'❌ 代理配置错误：{e}')
        print('⚠  将忽略无效代理，直接请求上交所/深交所官方接口。')
        proxy_url = ''
    if proxy_url:
        print(f'🌐 大陆代理已启用: {proxy_display_name(proxy_url)}')
    else:
        print('🌐 未配置大陆代理，直接请求上交所/深交所官方接口。')
    # v1 断点混入了周末数据和不可靠的深交所备用字段，先做一次性修复。
    if read_checkpoint_version() < CHECKPOINT_VERSION:
        old_results = read_all_results()
        if old_results:
            refresh_szse_history(old_results)

    today          = today_str()
    existing_dates = get_existing_dates()
    earliest       = min(existing_dates) if existing_dates else None
    latest         = max(existing_dates) if existing_dates else None
    history_done   = (earliest is not None and earliest <= HISTORY_START_DATE)

    print(f'📅 当前日期        : {today}')
    print(f'📂 已有数据范围    : {earliest} ~ {latest}（{len(existing_dates)} 个交易日）' if existing_dates else '📂 暂无本地数据')
    print(f'📚 历史已补全至2022: {"是" if history_done else "否"}')
    print()

    # 增量更新
    if latest is None:
        print('▶  Step 1：增量更新 — 暂无本地数据，转入首次历史采集。')
        results = []
    elif latest < today:
        print(f'▶  Step 1：增量更新')
        results, new_count, increment_status, no_data_dates = incremental_update()
        if new_count > 0:
            print(f'   本次新增 {new_count} 个交易日。')
        existing_dates = get_existing_dates()
        earliest       = min(existing_dates) if existing_dates else None
        history_done   = (earliest is not None and earliest <= HISTORY_START_DATE)
        if increment_status != 'completed':
            reason = {
                'network': '网络请求失败',
                'apierr': '交易所 API 返回异常',
                'interrupt': '更新被中断',
            }.get(increment_status, increment_status)
            print(f'\n❌ 增量更新失败（{reason}），未覆盖最新数据，保留仓库中的旧看板。')
            if proxy_url:
                print(f'   本次请求经过代理 {proxy_display_name(proxy_url)}。')
            return False
        if today in no_data_dates and is_weekday(today):
            print(f'\n⏳ {today} 的交易所数据尚未发布，保留已有数据并重新生成看板。')
    else:
        print(f'▶  Step 1：增量更新 — {today} 数据已存在，跳过。')
        results = read_all_results()

    # 历史补全
    if not history_done:
        print(f'\n▶  Step 2：历史补全')
        results, completed = collect_history()
        if not completed:
            print('\n❌ 历史数据补全未完成，保留仓库中的旧看板。')
            return False
    else:
        print(f'\n▶  Step 2：历史已补全至 2022-01-01，跳过。')
        completed = True

    if not results:
        print('\n❌ 无数据，请检查网络后重试。')
        return False

    print(f'\n共 {len(results)} 个交易日，生成输出文件...\n')

    # 获取上证指数数据
    print('▶  获取上证指数历史数据...')
    index_prices = get_shindex_data()

    # 补齐行情 / 主动净买入 / 汇金持仓，再组装快照
    print('▶  获取 ETF 日 K、主动净买入与汇金持仓...')
    quotes = fetch_etf_quotes()
    flow_date, flow = fetch_etf_flow()
    huijin_period, huijin = fetch_huijin_holdings()
    crypto = fetch_crypto_flows()
    snapshot = build_snapshot(
        results, index_prices=index_prices, quotes=quotes,
        flow=flow, flow_date=flow_date, huijin=huijin, huijin_period=huijin_period,
        crypto=crypto,
    )

    # 生成输出文件
    generate_html(snapshot, OUTPUT_HTML, completed=completed)
    if not completed:
        print('（历史尚未补齐，本次为阶段性预览）')

    if completed:
        webbrowser.open(OUTPUT_HTML)
        print('\n🌐 已在浏览器打开 HTML 看板。')
    else:
        print('\n📊 已生成当前数据预览。')
    return True


if __name__ == '__main__':
    raise SystemExit(0 if main() else 1)
