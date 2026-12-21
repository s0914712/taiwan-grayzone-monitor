#!/usr/bin/env python3
"""
航港局 AIS 資料收集腳本 - MPB 端點版
功能：從航港局「臺灣海域船舶即時資訊系統」收集 AIS 資料、分析軍演/漁撈熱區、維護歷史紀錄。
資料來源: https://mpbais.motcmpb.gov.tw/aismpb/tools/geojsonais.ashx
"""

import os
import re
import sys
import json
import random
import requests
import urllib3
from datetime import datetime, timezone, timedelta
from collections import defaultdict

from io_utils import atomic_write_json, load_json
from trajectory_core import compact_rt

# 船隻 profile 保留天數：最近 N 天未再出現即剔除，避免檔案無限成長
VESSEL_PROFILE_RETENTION_DAYS = 90

# 航港局 SSL 憑證缺少 Subject Key Identifier，停用驗證
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# --- 配置區 ---
DATA_DIR = 'data'
DOCS_DIR = 'docs'
OUTPUT_FILE = os.path.join(DATA_DIR, 'ais_snapshot.json')
HISTORY_FILE = os.path.join(DATA_DIR, 'vessel_history.json')
# vessel_profiles + ais_track_commercial are pipeline-only (not fetched by frontend).
# They live in data/ and are persisted between runs via Actions cache (not committed to git).
# ais_track_history stays in docs/ because frontend animation pages fetch it directly.
VESSEL_PROFILES_FILE = os.path.join(DATA_DIR, 'vessel_profiles.json')
AIS_HISTORY_FILE = os.path.join(DATA_DIR, 'ais_history.json')
AIS_TRACK_FILE = os.path.join(DOCS_DIR, 'ais_track_history.json')
AIS_TRACK_ANIMATION_FILE = os.path.join(DOCS_DIR, 'ais_track_animation.json')
AIS_TRACK_COMMERCIAL_FILE = os.path.join(DATA_DIR, 'ais_track_commercial.json')
# 本輪 delta（單行 JSONL）— workflow 每輪把它 append 進 ais-archive 分支永久歸檔。
# 主檔 append-and-trim（14/28 天）會丟棄舊 snapshot；歸檔分支累積全部歷史，
# 供離線（本機）航跡預測模型訓練使用。
AIS_TRACK_DELTA_FILE = os.path.join(DATA_DIR, 'track_delta.jsonl')
AIS_TRACK_COMMERCIAL_DELTA_FILE = os.path.join(DATA_DIR, 'track_commercial_delta.jsonl')
DASHBOARD_FILE = os.path.join(DOCS_DIR, 'data.json')
IDENTITY_EVENTS_FILE = os.path.join(DATA_DIR, 'identity_events.json')

# 身分變更事件：保留最近 5000 筆（漁網信標的事件不寫入，見 is_beacon_identity_event）
IDENTITY_EVENTS_MAX = 5000

# AIS 歷史快照：每天保留 12 筆（每 2 小時一筆），共保留 90 天 = 1080 筆
AIS_HISTORY_MAX_ENTRIES = 1080
# AIS 軌跡歷史：保留 14 天，每 2 小時一筆 = 168 筆
# (14 天完整檔供 analyze_suspicious / detect_ship_transfers / 航跡查詢使用)
AIS_TRACK_MAX_ENTRIES = 168
# 動畫專用精簡檔：僅最近 7 天，檔案約減半，加速動畫頁載入
# (前端 ais-animation 優先抓此檔)
AIS_TRACK_ANIMATION_DAYS = 7
# 商船軌跡歷史：同 28 天
AIS_TRACK_COMMERCIAL_MAX_ENTRIES = 336
# 筆數上限之外再加時間上限：只靠筆數時，AIS 斷線期間（例：09-07→09-17 零筆）
# 不會新增 entry，舊 entry 就一直留著 —— tier-2 曾留到 39 天前的資料，
# 一段 8 月的海纜徘徊因此連續 20 天把同一艘船推上 LINE 日報。
AIS_TRACK_MAX_DAYS = 14
AIS_TRACK_COMMERCIAL_MAX_DAYS = 28

MPB_URL = "https://mpbais.motcmpb.gov.tw/aismpb/tools/geojsonais.ashx"
MPB_HEADERS = {
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Accept-Encoding": "gzip, deflate, br",
    "Accept-Language": "en-US,en;q=0.9,zh;q=0.8,zh-TW;q=0.7",
    "Referer": "https://mpbais.motcmpb.gov.tw/aismpb/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/145.0.0.0 Safari/537.36"
    ),
    "X-Requested-With": "XMLHttpRequest",
}

# 台灣周邊 bounding box (用於過濾非台灣海域資料)
TAIWAN_BBOX = {'lat_min': 19, 'lat_max': 30, 'lon_min': 116, 'lon_max': 130}

FISHING_HOTSPOTS = {
    'taiwan_bank':   {'name': '台灣灘漁場',   'bounds': [[22.0, 117.0], [23.5, 119.5]]},
    'penghu':        {'name': '澎湖漁場',     'bounds': [[23.0, 119.0], [24.0, 120.0]]},
    'kuroshio_east': {'name': '東部黑潮漁場', 'bounds': [[22.5, 121.0], [24.5, 122.0]]},
    'northeast':     {'name': '東北漁場',     'bounds': [[24.8, 121.5], [25.8, 123.0]]},
    'southwest':     {'name': '西南沿岸漁場', 'bounds': [[22.0, 120.0], [23.0, 120.8]]},
}

# MPB Ship_and_Cargo_Type 對照表
# AIS 標準: 30-39 漁船, 35 軍事, 50-59 特殊, 60-69 客船, 70-79 貨船, 80-89 油輪
def classify_vessel_type(type_code):
    """根據 AIS Ship_and_Cargo_Type 碼分類船舶"""
    if type_code is None:
        return 'unknown'
    t = int(type_code)
    if 30 <= t <= 39:
        return 'fishing'
    elif t == 35:
        return 'military'
    elif 40 <= t <= 49:
        return 'high_speed'
    elif 50 <= t <= 59:
        return 'special'
    elif 60 <= t <= 69:
        return 'passenger'
    elif 70 <= t <= 79:
        return 'cargo'
    elif 80 <= t <= 89:
        return 'tanker'
    elif t == 0:
        return 'unknown'
    else:
        return 'other'

# --- 工具函式 ---

def is_in_zone(lat, lon, bounds):
    return (bounds[0][0] <= lat <= bounds[1][0] and
            bounds[0][1] <= lon <= bounds[1][1])


def is_in_taiwan_bbox(lat, lon):
    b = TAIWAN_BBOX
    return (b['lat_min'] <= lat <= b['lat_max'] and
            b['lon_min'] <= lon <= b['lon_max'])


# --- 大陸漁船識別 ---

_CN_PROVINCE_PATTERNS = [
    re.compile(r'^MIN', re.I),    # 福建 (閩)
    re.compile(r'^闽', re.I),
    re.compile(r'^閩', re.I),
    re.compile(r'^ZHE', re.I),    # 浙江
    re.compile(r'^浙', re.I),
    re.compile(r'^YUE', re.I),    # 廣東 (粵)
    re.compile(r'^粤', re.I),
    re.compile(r'^粵', re.I),
    re.compile(r'^LU\s?YU', re.I),  # 山東 (魯)
    re.compile(r'^鲁', re.I),
    re.compile(r'^魯', re.I),
    re.compile(r'^QIONG', re.I),  # 海南 (瓊)
    re.compile(r'^琼', re.I),
    re.compile(r'^瓊', re.I),
    re.compile(r'^SU\s?YU', re.I),  # 江蘇
    re.compile(r'^苏', re.I),
    re.compile(r'^蘇', re.I),
    re.compile(r'^GUI', re.I),    # 廣西 (桂)
    re.compile(r'^桂', re.I),
    re.compile(r'^XIANG', re.I),  # 湖南 (湘)
    re.compile(r'^湘', re.I),
    re.compile(r'^JIN\s?YU', re.I),  # 天津 (津)
    re.compile(r'^津', re.I),
    re.compile(r'^LIAO', re.I),   # 遼寧
    re.compile(r'^辽', re.I),
    re.compile(r'^遼', re.I),
]
_CN_YU_PATTERN = re.compile(r'YU[.\s]*\d', re.I)


def is_cn_fishing_vessel(name):
    """判斷船名是否符合大陸漁船命名模式"""
    if not name:
        return False
    n = name.upper()
    for pat in _CN_PROVINCE_PATTERNS:
        if pat.search(n):
            return True
    if _CN_YU_PATTERN.search(n):
        return True
    return False


# --- SOCKS5 代理設定 ---
# 從環境變數 POOL 或 PROXY_LIST 讀取代理清單
# 格式: 每行一筆 host:port:user:pass（POOL 用換行分隔，PROXY_LIST 用逗號分隔）

# 代理 scheme —— 這一行決定 AIS 端點會不會被代理商擋掉：
#   socks5h  DNS 由「代理端」解析，SOCKS CONNECT 送出的是**主機名**
#            （mpbais.motcmpb.gov.tw）
#   socks5   DNS 由「本機」先解析，代理只看得到一個**IP**
# 2026-09 AIS 連續十天抓不到（ais_snapshot 停在 09-07），代理商 Byteful 客服
# 回覆：「This looks to be as you are accessing it via the IP address rather
# than the hostname」—— 也就是他們的黑/白名單是比對主機名，requests 預設的
# socks5:// 先在本機解析成 IP，名單比不到就落進黑名單。因此主要方案固定用
# socks5h，socks5 只留作後備（少數代理不支援 domain ATYP 時才用得上）。
# 可用環境變數 PROXY_SCHEME 覆寫（逗號分隔，依序嘗試）以便臨時驗證。
PROXY_SCHEMES = ('socks5h', 'socks5')

# 總嘗試次數上限。兩種 scheme **交錯**進行（見 build_proxy_attempts），所以
# 12 次 = 6 個代理 × 2 種 scheme。
#
# 為什麼不再是「先掃完主要 scheme 再退回後備」：2026-09-17 15:0x 的那輪，前 30 次
# socks5h 全部 0x05（代理端解析不出主機名），第 31 次 socks5 一次就成功、抓回
# 6840 筆。分段式讓當下唯一能通的路排在最後順位，前面 30 次全是白費的 3 分鐘；
# 若當時 fallback 只剩 1 次，整輪就會直接失敗。兩種 scheme 誰能通會隨代理商的
# 規則與 DNS 狀態變動，所以不要賭順序，交錯試。
MAX_PROXY_ATTEMPTS = 16

# 代理端 DNS 解析失敗的 REP code。Byteful 對解析不出的主機名回 0x04（2026-11
# 實測，連不存在的網域也是 0x04）或 0x05（2026-09 實測）。這是代理商**全網**的
# resolver 狀態，不是單一出口的問題 —— 2026-11-30 proxy-diagnose 三個出口的
# socks5h 全部 0x04，同一輪 socks5（IP 形式）卻有兩個出口回 200、3.4MB。
# 所以 socks5h 第一次撞到這個碼，本輪剩下的嘗試就全部留給其他 scheme。
# 反之 IP 形式的 0x02 是**逐出口**不同（同一輪 8386 擋、8502/8769 通），
# 不能據此停用 socks5，只能多換幾個出口。
PROXY_RESOLVER_FAILURE_RE = re.compile(r'\b0x0[45]\b')


def _parse_proxy_line(line):
    """解析 host:port:user:pass 格式的代理行"""
    parts = line.strip().split(':')
    if len(parts) == 4:
        return {'host': parts[0], 'port': int(parts[1]), 'user': parts[2], 'pass': parts[3]}
    return None


def get_proxy_list():
    """從環境變數 POOL / PROXY_LIST 取得 SOCKS5 代理列表"""
    # 1. POOL 環境變數（換行分隔，最高優先）
    pool_val = os.environ.get('POOL', '').strip()
    if pool_val:
        lines = [l.strip() for l in pool_val.splitlines() if l.strip() and not l.startswith('#')]
        proxies = [_parse_proxy_line(l) for l in lines]
        proxies = [p for p in proxies if p]
        if proxies:
            print(f"  📋 從 POOL 環境變數載入代理清單 ({len(proxies)} 個)")
            return proxies

    # 2. PROXY_LIST 環境變數（逗號分隔）
    env_val = os.environ.get('PROXY_LIST', '').strip()
    if env_val:
        proxies = [_parse_proxy_line(e) for e in env_val.split(',')]
        proxies = [p for p in proxies if p]
        if proxies:
            print(f"  📋 使用 PROXY_LIST 環境變數代理清單 ({len(proxies)} 個)")
            return proxies

    print("  ❌ 未設定 POOL 或 PROXY_LIST 環境變數 — 無法透過代理擷取 AIS。"
          "請設定 secrets.POOL（每行一筆 host:port:user:pass）")
    return []


def get_proxy_schemes():
    """代理 scheme 順序；PROXY_SCHEME 環境變數可覆寫（逗號分隔）。"""
    override = os.environ.get('PROXY_SCHEME', '').strip()
    if override:
        schemes = tuple(x.strip() for x in override.split(',') if x.strip())
        if schemes:
            return schemes
    return PROXY_SCHEMES


def build_proxy_url(proxy, scheme='socks5h'):
    """組出 requests 用的代理 URL。scheme 決定 DNS 在哪一端解析。"""
    return f"{scheme}://{proxy['user']}:{proxy['pass']}@{proxy['host']}:{proxy['port']}"


def iter_proxy_attempts(proxy_list, schemes=PROXY_SCHEMES,
                        max_attempts=MAX_PROXY_ATTEMPTS, dead_schemes=None):
    """逐一產生 (proxy, scheme)：每個代理把所有 scheme 都試過才換下一個。

    交錯（而非先掃完一種 scheme 再退回另一種）的理由見 MAX_PROXY_ATTEMPTS 的
    註解——分段式會把當下唯一能通的 scheme 排到最後順位。

    dead_schemes 是呼叫端在迴圈中途可以加入的 set（見
    is_proxy_resolver_failure）：被停用的 scheme 之後不再產生，省下的次數
    全部讓給還活著的 scheme。總次數仍以 max_attempts 為界。
    """
    if not proxy_list or not schemes:
        return
    dead = dead_schemes if dead_schemes is not None else set()
    made = 0
    for proxy in proxy_list:
        for scheme in schemes:
            if scheme in dead:
                continue
            yield proxy, scheme
            made += 1
            if made >= max_attempts:
                return


def build_proxy_attempts(proxy_list, schemes=PROXY_SCHEMES,
                         max_attempts=MAX_PROXY_ATTEMPTS):
    """iter_proxy_attempts 的靜態版（沒有中途停用 scheme）。"""
    return list(iter_proxy_attempts(proxy_list, schemes, max_attempts))


def is_proxy_resolver_failure(scheme, error_text):
    """socks5h 的失敗是不是代理端 DNS 解析不出來（→ 本輪停用 socks5h）。"""
    return scheme == 'socks5h' and bool(
        PROXY_RESOLVER_FAILURE_RE.search(error_text or ''))


def fetch_via_proxies(proxy_list, schemes, url=None, headers=None,
                      max_attempts=MAX_PROXY_ATTEMPTS, get=None, on_success=None):
    """透過代理池抓 url。回傳 (resp, json, 嘗試次數, 最後錯誤, 停用的 scheme)。

    成功時最後錯誤為 None；全部失敗時 resp/json 為 None。get 可注入（測試用）；
    on_success(proxy, scheme) 在成功時呼叫一次（用來記住這次通的出口）。
    """
    get = get or requests.get
    url = url or MPB_URL
    headers = headers if headers is not None else MPB_HEADERS
    dead = set()
    made = 0
    last_error = None
    for p, scheme in iter_proxy_attempts(proxy_list, schemes, max_attempts, dead):
        made += 1
        proxy_url = build_proxy_url(p, scheme)
        try:
            print(f"  🔄 嘗試代理 #{made} (port {p['port']}, {scheme})...")
            resp = get(url, headers=headers,
                       proxies={"http": proxy_url, "https": proxy_url},
                       timeout=60, verify=False)
            resp.raise_for_status()
            data = resp.json()
            print(f"  ✅ 代理連線成功 (port {p['port']}, {scheme})")
            if on_success:
                try:
                    on_success(p, scheme)
                except Exception as e:  # 記不住偏好不該讓已抓到的資料作廢
                    print(f"  ⚠️ 無法記錄成功的出口：{e}")
            return resp, data, made, None, dead
        except (requests.RequestException, ValueError) as e:
            last_error = str(e)
            print(f"  ❌ 代理 #{made} ({scheme}) 失敗: {last_error}")
            alive = [s for s in schemes if s not in dead and s != scheme]
            if alive and is_proxy_resolver_failure(scheme, last_error):
                dead.add(scheme)
                print(f"  ⏭️  {scheme} 代理端解析不出主機名（全網狀態，非單一出口）"
                      f"→ 本輪剩餘嘗試全改用 {', '.join(alive)}")
    return None, None, made, last_error, dead


# --- 優先使用上次成功的出口 ---
# Byteful 住宅代理的每個 port 對應一個出口；哪些出口通航港局會隨時間變（11-30 通的
# 8502，12-02 就 0x04）。所以不釘死某個 port，而是「上次成功的 port + scheme 排第一，
# 失敗就照常輪替」：它還通就一次成功，不通也只多花一次嘗試。
# 檔案只記 port 與 scheme —— repo 與 Actions log 都是公開的，代理 host／帳密不落地。
# PROXY_PREFER_PORT 環境變數可手動指定（覆寫檔案）。
PROXY_PREFERENCE_FILE = os.path.join(DATA_DIR, 'proxy_preference.json')


def load_proxy_preference(path=None):
    """回傳 {'port': int, 'scheme': str|None} 或 None。"""
    override = os.environ.get('PROXY_PREFER_PORT', '').strip()
    if override.isdigit():
        return {'port': int(override), 'scheme': None}
    pref = load_json(path or PROXY_PREFERENCE_FILE, default=None)
    if isinstance(pref, dict) and isinstance(pref.get('port'), int):
        scheme = pref.get('scheme')
        return {'port': pref['port'],
                'scheme': scheme if scheme in ('socks5', 'socks5h') else None}
    return None


def apply_proxy_preference(proxy_list, schemes, pref):
    """把偏好的 port 移到最前面、偏好的 scheme 排第一。不改其他順序，回傳新的 (list, tuple)。"""
    if not pref:
        return list(proxy_list), tuple(schemes)
    preferred = [p for p in proxy_list if p.get('port') == pref['port']]
    rest = [p for p in proxy_list if p.get('port') != pref['port']]
    scheme = pref.get('scheme')
    if scheme in schemes:
        schemes = (scheme,) + tuple(s for s in schemes if s != scheme)
    return preferred + rest, tuple(schemes)


def save_proxy_preference(proxy, scheme, path=None, now=None):
    """記住這次成功的 port/scheme；跟上次相同就不寫（避免每輪都產生 git diff）。"""
    path = path or PROXY_PREFERENCE_FILE
    old = load_json(path, default=None)
    if isinstance(old, dict) and old.get('port') == proxy['port'] and old.get('scheme') == scheme:
        return False
    now = now or datetime.now(timezone.utc)
    atomic_write_json(path, {'port': proxy['port'], 'scheme': scheme,
                             'since': now.isoformat(timespec='seconds')})
    return True


# --- LNG / 天然氣船偵測 ---

_LNG_NAME_KEYWORDS = re.compile(
    r'\bLNG\b|\bLPG\b|\bFSRU\b|\bMETHANE\b|\bGAS\b', re.I
)

# AIS type 84 = tanker carrying DG/HS/HNS (often LNG/LPG)
_LNG_TYPE_CODES = {84}


def _is_lng_vessel(name, type_code):
    """判斷是否為 LNG/天然氣相關船舶"""
    if name and _LNG_NAME_KEYWORDS.search(name):
        return True
    if type_code is not None and int(type_code) in _LNG_TYPE_CODES:
        return True
    return False


# --- 中國公務/特殊關注船偵測 (Government / Special-interest Vessels) ---
# AIS 船種碼無法可靠識別這類船：實測會廣播 type 90(other)、50-59(special)、
# 甚至 30-39(漁船) 等不實船種，因此改以「船名關鍵字」判定，並細分子類別：
#   coastguard 海警 (China Coast Guard, CCG)
#   msa        海巡 (海事局 Maritime Safety Administration)
#   rescue     海救 (救助打撈局 Rescue & Salvage：東/南/北海救)
#   research   科研/情報船 (科學考察/海洋調查船，常涉疑似違法投放儀器或闖入限制海域，
#              例：向陽紅18、東方紅3、同濟、實驗、科學、探索)
# 這些常以「编队」形式或單獨行動，同屬灰色地帶工具。
# 聚焦中國船，不納入台灣海巡署關鍵字，以免誤併我方公務船。
#
# 註：曾考慮以 MMSI 區段（如 413875xxx）輔助判定，但實測該號段與民用船共用
# （例：HUAHANG10DP / 413875213 並非海警船），會造成誤判，故僅採船名關鍵字。
# 研究船關鍵字以詞界（\b）限制，避免誤抓（例：AN TONG JING TANG 不應命中 TONG JI）。
_GOV_VESSEL_PATTERNS = [
    ('coastguard', re.compile(
        r'COAST\s*GUARD|\bCCG\d*\b|HAI\s*JING|海警|中国海警|中國海警|CHINA\s*COAST',
        re.I)),
    ('msa', re.compile(r'HAI\s*XUN|海巡', re.I)),
    ('rescue', re.compile(
        r'(DONG|NAN|BEI)\s*HAI\s*JIU|[东東南北]海救|海救', re.I)),
    ('research', re.compile(
        r'XIANG\s*YANG\s*HONG|DONG\s*FANG\s*HONG|\bTONG\s*JI\b|\bKE\s*XUE\b|'
        r'\bSHI\s*YAN|\bTAN\s*SUO|ZHU\s*HAI\s*YUN|'
        r'向阳红|向陽紅|东方红|東方紅|同济|同濟|科学考察|科考|勘探|'
        r'海洋调查|海洋調查|实验|實驗|探索',
        re.I)),
]


# 已知中國公務船「精確 MMSI」對照表 — 不是前綴判定（413875 段與民船共用的
# 結論不變），而是逐艘、有船名廣播實證的個別 MMSI。用途：這些船之後若改播
# 數字或無意義船名（海警船常見），仍能以 MMSI 辨識。新增條目時必附證據註解。
KNOWN_GOV_MMSI = {
    '413875010': 'coastguard',  # 海警1401 — 2026-07-11 廣播 CHINACOASTGUARD1401
    '413875052': 'coastguard',  # 海警2102 — 廣播 CHINACOASTGUARD2102
    '413875186': 'coastguard',  # 海警13601 — 廣播 CHINACOASTGUARD13601
    # 以下 2026-12-04 SeaVision（AIS 船種 55 執法＋船名 COASTGUARD 檢索）逐艘比對船名廣播：
    '412023518': 'coastguard',  # 海警23518 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD23518
    '412528615': 'coastguard',  # 海警21614 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21614
    '413023515': 'coastguard',  # 海警23515 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD23515
    '413875033': 'coastguard',  # 海警2301 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD2301
    '413875036': 'coastguard',  # 海警2304 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD2304
    '413875054': 'coastguard',  # 海警2504 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD2504
    '413875308': 'coastguard',  # 海警14531 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD14531
    '413875341': 'coastguard',  # 海警3502 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD3502
    '413875348': 'coastguard',  # 海警3101 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD3101
    '413875373': 'coastguard',  # 海警4303 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD4303
    '413875374': 'coastguard',  # 海警4304 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD4304
    '413875404': 'coastguard',  # 海警5204 — 2026-12-04 SeaVision 廣播 CHINA COASTGUARD5204
    '413875411': 'coastguard',  # 海警5901 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD5901
    '413875429': 'coastguard',  # 海警21579 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21579
    '413875432': 'coastguard',  # 海警21584 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21584
    '413875435': 'coastguard',  # 海警21587 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21587
    '413875551': 'coastguard',  # 海警21506 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21506
    '413875553': 'coastguard',  # 海警21508 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21508
    '413875561': 'coastguard',  # 海警21516 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21516
    '413875569': 'coastguard',  # 海警21524 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21524
    '413875582': 'coastguard',  # 海警21537 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21537
    '413875583': 'coastguard',  # 海警21538 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21538
    '413875591': 'coastguard',  # 海警21546 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21546
    '413875610': 'coastguard',  # 海警21606 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21606
    '413875612': 'coastguard',  # 海警21608 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21608
    '413875617': 'coastguard',  # 海警613 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD613
    '413875618': 'coastguard',  # 海警614 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD614
    '413875624': 'coastguard',  # 海警21559 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21559
    '413875626': 'coastguard',  # 海警21561 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21561
    '413875627': 'coastguard',  # 海警21562 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21562
    '413875631': 'coastguard',  # 海警21567 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21567
    '413875632': 'coastguard',  # 海警21568 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21568
    '413875636': 'coastguard',  # 海警21572 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21572
    '413875637': 'coastguard',  # 海警21573 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD21573
    '413875679': 'coastguard',  # 海警22515 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD22515
    '413875699': 'coastguard',  # 海警23512 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD23512
    '413875711': 'coastguard',  # 海警23602 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD23602
    '413875742': 'coastguard',  # 海警31519 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD31519
    '413875743': 'coastguard',  # 海警23517 — 2026-12-04 SeaVision 廣播 CHINACOASTGUARD23517
}

# 純數字船名（3-5 位，如「1401」）＋中國 MID → 公務船「候選」旗標。
# 注意：不能用「船名含四位數字」判定 — 中國漁船大量使用數字尾碼
# （例：MINXIAYU01401 閩夏漁01401 是漁船），必須是「整個船名就是數字」才算。
_PURE_DIGIT_NAME_RE = re.compile(r'^\d{3,5}$')
_CN_MIDS = ('412', '413', '414')

# 「HAI JING」單獨出現時也是台灣常見船名「海景」的拼音（實測 MID 416、花蓮外海的
# HAI JING）。台灣 MID 的船只有在明確寫出 COAST GUARD／CCG／海警 時才算海警。
_CCG_EXPLICIT_RE = re.compile(r'COAST\s*GUARD|\bCCG\d*\b|海警|CHINA\s*COAST', re.I)

# 地方海上執法船（漁政／海監／交通執法／公安）與 AIS 船種 35（軍事行動）、55（執法）。
# 不屬於上面四個子類別，也不會被船名漁船規則或商船分層收進航跡 —— 實測快照裡
# 中国海监8027（金門外）、CMS8001（馬祖外）、中国渔政 33411 等每輪都在，卻從未累積航跡。
# 只標候選旗標、保留 tier-1，不自動歸類。HAI JIAN(?!G) 避開 HAI JIANG（海江）。
_ENFORCEMENT_NAME_RE = re.compile(
    r'HAI\s*JIAN(?!G)|YU\s*ZHENG|ZHI\s*FA|GONG\s*AN\b|\bCMS\s*\d|'
    r'海监|海監|渔政|漁政|执法|執法|公安', re.I)
_ENFORCEMENT_TYPE_CODES = (35, 55)


def classify_gov_vessel(name, mmsi=None):
    """回傳子類別 'coastguard'/'msa'/'rescue'/'research'，非目標船回傳 None。

    先比對船名關鍵字；未命中時查 KNOWN_GOV_MMSI 精確對照表（mmsi 有給才查）。
    """
    if name:
        for category, pat in _GOV_VESSEL_PATTERNS:
            if pat.search(name):
                if (category == 'coastguard' and str(mmsi or '').startswith('416')
                        and not _CCG_EXPLICIT_RE.search(name)):
                    continue
                return category
    if mmsi:
        return KNOWN_GOV_MMSI.get(str(mmsi))
    return None


def is_gov_candidate(name, mmsi, type_code=None):
    """中國 MID ＋（純數字船名／地方執法船名／AIS 船種 35、55）→ 公務船候選
    （不自動歸類，只標旗、保留 tier-1 航跡供人工檢視）。"""
    if not mmsi or str(mmsi)[:3] not in _CN_MIDS:
        return False
    if name and (_PURE_DIGIT_NAME_RE.match(name.replace(' ', ''))
                 or _ENFORCEMENT_NAME_RE.search(name)):
        return True
    try:
        return int(type_code) in _ENFORCEMENT_TYPE_CODES
    except (TypeError, ValueError):
        return False


def is_coast_guard_vessel(name, mmsi=None):
    """相容舊介面：判斷是否為海警船（coastguard 子類）。"""
    return classify_gov_vessel(name, mmsi) == 'coastguard'


# --- 資料收集 ---

def collect_ais_data():
    """從航港局 MPB 端點取得即時 AIS GeoJSON 資料（支援 SOCKS5 代理）"""
    use_proxy = os.environ.get('USE_PROXY', '').lower() in ('1', 'true', 'yes')

    if use_proxy:
        print(f"🚀 正在透過 SOCKS5 代理從航港局擷取 AIS 資料...")
        proxy_list = get_proxy_list()
        if not proxy_list:
            # 無代理可用：回傳空 dict，main 會保留上次快照（CI 沿用舊資料）
            return {}
        random.shuffle(proxy_list)
        schemes = get_proxy_schemes()
        pref = load_proxy_preference()
        if pref and any(p['port'] == pref['port'] for p in proxy_list):
            print(f"  ⭐ 先試上次成功的出口 port {pref['port']}"
                  f"（{pref['scheme'] or '依預設 scheme 順序'}）")
            proxy_list, schemes = apply_proxy_preference(proxy_list, schemes, pref)
        resp, geojson, made, last_error, dead = fetch_via_proxies(
            proxy_list, schemes, on_success=save_proxy_preference)

        if geojson is None:
            print(f"❌ 所有代理皆失敗（{made} 次嘗試）")
            if 'socks5h' in dead:
                print("  💡 socks5h：代理端解析不出 mpbais.motcmpb.gov.tw；"
                      "socks5（IP 形式）換了這麼多出口也全數失敗 —— "
                      "用 proxy-diagnose.yml 看控制組 example.com 是否也被擋")
            if last_error and '0x04' in last_error:
                # IP 形式（socks5）的 0x04 不是 DNS 問題：Byteful 後台記為 8213
                # 「No node found for given parameters」（2026-12-08 實測）
                print("  💡 IP 形式回 0x04 = Byteful 8213「找不到符合帳號參數的節點」"
                      "—— 檢查 POOL 使用者名稱的參數（國家／城市／ISP／session）或聯絡 Byteful")
            return {}
    else:
        print(f"🚀 正在直接從航港局擷取 AIS 資料（本機模式）...")
        try:
            resp = requests.get(MPB_URL, headers=MPB_HEADERS, timeout=30, verify=False)
            resp.raise_for_status()
            geojson = resp.json()
        except requests.RequestException as e:
            print(f"❌ 請求失敗: {e}")
            return {}

    features = geojson.get("features", [])
    print(f"  HTTP {resp.status_code} | {len(resp.content):,} bytes | {len(features)} features")

    vessels = {}
    skipped = 0

    for feat in features:
        props = feat.get("properties", {})
        coords = feat.get("geometry", {}).get("coordinates", [None, None])

        lon = coords[0] if coords and len(coords) > 0 else None
        lat = coords[1] if coords and len(coords) > 1 else None

        if lon is None or lat is None:
            skipped += 1
            continue

        # 過濾超出台灣海域範圍的資料
        if not is_in_taiwan_bbox(lat, lon):
            skipped += 1
            continue

        mmsi = str(props.get("MMSI", "")).strip()
        if not mmsi or mmsi == "0":
            skipped += 1
            continue

        ship_name = str(props.get("ShipName", "")).strip()
        type_code = props.get("Ship_and_Cargo_Type")
        type_name = classify_vessel_type(type_code)
        sog = props.get("SOG", 0.0) or 0.0
        cog = props.get("COG", 0.0) or 0.0
        record_time = props.get("Record_Time", "")
        destination = str(props.get("Destination", "")).strip()

        # 區域判定
        fishing_hotspot = next(
            (hid for hid, h in FISHING_HOTSPOTS.items()
             if is_in_zone(lat, lon, h['bounds'])),
            None
        )

        # 可疑判定已停用（原 CSIS 方法論），改由 analyze_suspicious.py 綜合分析
        suspicious = False

        # LNG / 天然氣船偵測
        is_lng = _is_lng_vessel(ship_name, type_code)

        # 中國公務船偵測（海警/海巡/海救），命中時覆寫 type_name，
        # 修正 AIS 將公務船誤報為漁船/special/other 的問題。
        # 名稱未命中時查 KNOWN_GOV_MMSI 精確對照表（防已知公務船改播數字船名）
        gov_type = classify_gov_vessel(ship_name, mmsi)
        is_coast_guard = gov_type == 'coastguard'
        if gov_type:
            type_name = gov_type
        gov_candidate = not gov_type and is_gov_candidate(ship_name, mmsi, type_code)

        vessels[mmsi] = {
            'mmsi': mmsi,
            'name': ship_name if ship_name else f'MMSI-{mmsi}',
            'imo': str(props.get("IMO_Number", "")).strip(),
            'call_sign': str(props.get("Call_Sign", "")).strip(),
            'lat': lat,
            'lon': lon,
            'type': type_code,
            'type_name': type_name,
            'speed': float(sog),
            'heading': float(cog),
            'nav_status': str(props.get("Navigational_Status", "")),
            'destination': destination,
            'is_lng': is_lng,
            'is_coast_guard': is_coast_guard,
            'gov_type': gov_type,
            **({'gov_candidate': True} if gov_candidate else {}),
            'in_fishing_hotspot': fishing_hotspot,
            'suspicious': suspicious,
            'record_time': record_time,
            'last_update': datetime.now(timezone.utc).isoformat(),
        }

    print(f"  ✅ 有效船舶: {len(vessels)} | 跳過: {skipped}")
    return vessels


# --- 分析 ---

def analyze_data(vessels):
    stats = {
        'total_vessels': len(vessels),
        'fishing_vessels': sum(1 for v in vessels.values() if v['type_name'] == 'fishing'),
        'coast_guard_vessels': sum(1 for v in vessels.values() if v.get('is_coast_guard')),
        'gov_vessels': sum(1 for v in vessels.values() if v.get('gov_type')),
        'suspicious_count': 0,
        'avg_speed': 0.0,
        'by_type': defaultdict(int),
        'in_fishing_hotspots': {k: 0 for k in FISHING_HOTSPOTS},
    }

    if not vessels:
        stats['by_type'] = {}
        return stats

    total_speed = 0
    for v in vessels.values():
        stats['by_type'][v['type_name']] += 1
        if v['in_fishing_hotspot']:
            stats['in_fishing_hotspots'][v['in_fishing_hotspot']] += 1
        if v['suspicious']:
            stats['suspicious_count'] += 1
        total_speed += v['speed']

    stats['avg_speed'] = round(total_speed / len(vessels), 2)
    stats['by_type'] = dict(stats['by_type'])
    return stats


# --- 身分變更偵測 ---

_beacon_rules = None


def is_beacon_identity_event(event):
    """這筆身分變更是不是漁網信標／浮標發出的（電量 % 跳動、電壓、BUOY、9xx…）。

    2026-12 實測：5,000 筆上限裡 96.6% 是 `BUOY43146-03-76%` → `-75%` 這種電量變化，
    檔案只涵蓋 4.75 小時 —— 評分的「近 7 天身分變更」實際只看到 5 小時，tier-2 也把
    這些信標當成「身分變更船」收進來（歸檔的 tier-2 有 55% 是信標）。
    排除規則沿用 analyze_suspicious.EXCLUSION_RULES；只因 MMSI 無效／MID 未指配
    被排除的保留 —— 那是評分「同名分身」安全閥要看的假身分，不是信標。
    """
    global _beacon_rules
    if _beacon_rules is None:
        try:
            import analyze_suspicious as _asus
            _beacon_rules = (_asus.check_exclusion_rules,
                             set(_asus.ALIAS_OVERRIDABLE_RULES))
        except Exception as e:  # 規則載入失敗 → 不過濾，寧可多存
            print(f"⚠️ 載入排除規則失敗，身分事件不過濾信標: {e}")
            _beacon_rules = (None, set())
    check, overridable = _beacon_rules
    if check is None:
        return False
    names = {str(c.get(k)) for c in event.get('changes', [])
             if c.get('field') == 'name' for k in ('old', 'new') if c.get(k)}
    excluded, matched = check(str(event.get('mmsi', '')), names)
    return excluded and not {r['id'] for r in matched} <= overridable


def detect_identity_changes(vessels, profiles):
    """比對當前船舶資料與歷史 profile，偵測船名/呼號/IMO 變更"""
    events = []
    now_str = datetime.now(timezone.utc).isoformat()

    for v in vessels.values():
        mmsi = v['mmsi']
        if mmsi not in profiles:
            continue
        p = profiles[mmsi]
        changes = []

        # 比對船名
        old_name = p.get('last_name', '')
        new_name = v.get('name', '')
        if old_name and new_name and old_name != new_name:
            changes.append({'field': 'name', 'old': old_name, 'new': new_name})

        # 比對呼號
        old_cs = p.get('last_call_sign', '')
        new_cs = v.get('call_sign', '')
        if old_cs and new_cs and old_cs != new_cs:
            changes.append({'field': 'call_sign', 'old': old_cs, 'new': new_cs})

        # 比對 IMO
        old_imo = p.get('last_imo', '')
        new_imo = v.get('imo', '')
        if old_imo and new_imo and old_imo != new_imo:
            changes.append({'field': 'imo', 'old': old_imo, 'new': new_imo})

        if changes:
            events.append({
                'mmsi': mmsi,
                'timestamp': now_str,
                'changes': changes,
                'multi_field': len(changes) > 1,
                'lat': v['lat'],
                'lon': v['lon'],
                'in_fishing_hotspot': v.get('in_fishing_hotspot'),
            })

    return events


# --- 儲存 ---

def trim_track_history(history, max_entries, max_days, now=None):
    """保留最後 max_entries 筆，且丟掉早於 max_days 天的 entry。

    時間戳無法解析的 entry 保留（交給筆數上限處理），避免格式意外把整檔清空。
    """
    history = history[-max_entries:]
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=max_days)
    kept = []
    for entry in history:
        try:
            ts = datetime.fromisoformat(str(entry.get('timestamp', '')).replace('Z', '+00:00'))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
        except ValueError:
            kept.append(entry)
            continue
        if ts >= cutoff:
            kept.append(entry)
    return kept


def _rt_field(v, now_epoch):
    """航跡點的 `rt`（定位時刻落後快照幾秒）。只在移動船、落後 ≥1 分鐘時寫入，
    其餘回傳空 dict —— tier-1 是瀏覽器下載的大檔。規則見 trajectory_core.compact_rt。"""
    rt = compact_rt(v.get('record_time'), now_epoch, v.get('speed'))
    return {'rt': rt} if rt is not None else {}


def save_all(vessels, stats):
    """統一儲存入口，確保輸出檔案格式一致"""
    now_dt = datetime.now(timezone.utc)
    now_str = now_dt.isoformat()
    now_epoch = now_dt.timestamp()
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(DOCS_DIR, exist_ok=True)

    vessel_list = list(vessels.values())

    # API 回傳 0 艘時保留舊快照，避免清空有效資料
    # （常見於 GitHub Actions：MPB API 封鎖境外 IP）
    if not vessel_list:
        print(f"  ⚠️ 本次取得 0 艘船，保留既有快照，跳過覆寫")
        return

    # 1. 儲存快照
    full_output = {
        'updated_at': now_str,
        'source': 'MPB_geojsonais',
        'statistics': stats,
        'vessels': vessel_list,
    }
    atomic_write_json(OUTPUT_FILE, full_output)
    print(f"  📄 快照已儲存: {OUTPUT_FILE} ({len(vessel_list)} 艘)")

    # 2. 更新歷史紀錄 (追加每日摘要)
    history = load_json(HISTORY_FILE, [], expect_type=list)

    history.append({
        'timestamp': now_str,
        'total_vessels': stats['total_vessels'],
        'fishing_vessels': stats['fishing_vessels'],
        'suspicious_count': stats['suspicious_count'],
        'by_type': stats['by_type'],
    })

    # 保留最近 1000 筆歷史
    history = history[-1000:]
    atomic_write_json(HISTORY_FILE, history)

    # 2a. 更新船隻行為 profile（供 analyze_suspicious.py CSIS 分析使用）
    profiles = load_json(VESSEL_PROFILES_FILE, {}, expect_type=dict)

    # 2a-1. 偵測身分變更（必須在更新 profile 之前）
    new_events = detect_identity_changes(vessels, profiles)
    if new_events:
        # 載入既有事件，追加新事件，濾掉漁網信標（既有檔裡的舊信標事件一併清掉），保留上限
        id_events = load_json(IDENTITY_EVENTS_FILE, [], expect_type=list)
        id_events.extend(new_events)
        before = len(id_events)
        id_events = [e for e in id_events if not is_beacon_identity_event(e)]
        dropped = before - len(id_events)
        id_events = id_events[-IDENTITY_EVENTS_MAX:]
        atomic_write_json(IDENTITY_EVENTS_FILE, id_events)
        print(f"  🔄 偵測到 {len(new_events)} 筆身分變更事件 (濾掉信標 {dropped} 筆，累計 {len(id_events)} 筆)")

    # 2a-2. 更新 profile（含 last_* 追蹤欄位）
    for v in vessel_list:
        mmsi = v['mmsi']
        if mmsi not in profiles:
            profiles[mmsi] = {
                'mmsi': mmsi,
                'names_seen': [],
                'types_seen': [],
                'total_snapshots': 0,
                'fishing_hotspot_snapshots': 0,
                'last_seen_timestamps': [],
            }

        p = profiles[mmsi]
        p['total_snapshots'] += 1

        # 記錄不同船名
        if v['name'] and v['name'] not in p['names_seen']:
            p['names_seen'].append(v['name'])
        # 記錄不同船型
        if v['type_name'] and v['type_name'] not in p['types_seen']:
            p['types_seen'].append(v['type_name'])
        # 漁撈熱點快照計數
        if v.get('in_fishing_hotspot'):
            p['fishing_hotspot_snapshots'] += 1
        # 最近出現時間（保留最近 50 筆，用於 going dark 偵測）
        p['last_seen_timestamps'].append(now_str)
        p['last_seen_timestamps'] = p['last_seen_timestamps'][-50:]

        # 更新 last_* 欄位（供下次身分變更比對）
        if v.get('name'):
            p['last_name'] = v['name']
        if v.get('call_sign'):
            p['last_call_sign'] = v['call_sign']
        if v.get('imo'):
            p['last_imo'] = v['imo']

    # Prune profiles not seen in last N days + cap list fields (keeps size bounded)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=VESSEL_PROFILE_RETENTION_DAYS)).isoformat()
    before_count = len(profiles)
    profiles = {
        mmsi: p for mmsi, p in profiles.items()
        if p.get('last_seen_timestamps') and p['last_seen_timestamps'][-1] >= cutoff
    }
    for p in profiles.values():
        if len(p.get('names_seen', [])) > 20:
            p['names_seen'] = p['names_seen'][-20:]
        if len(p.get('types_seen', [])) > 5:
            p['types_seen'] = p['types_seen'][-5:]
    pruned = before_count - len(profiles)

    # Compact JSON (no indent) — file is large, whitespace waste matters
    atomic_write_json(VESSEL_PROFILES_FILE, profiles, compact=True)
    print(f"  👤 船隻 profile 已更新: {VESSEL_PROFILES_FILE} ({len(profiles)} 艘, pruned {pruned} 艘 >{VESSEL_PROFILE_RETENTION_DAYS}d)")

    # 2b. AIS 歷史快照（每天 12 筆，每 2 小時一筆，供前端趨勢圖使用）
    now = datetime.now(timezone.utc)
    today_str = now.strftime('%Y-%m-%d')
    period = (now.hour // 2) * 2  # 0, 2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22
    period_key = f"{today_str}_{period:02d}"

    suspicious_vessels = [
        {
            'mmsi': v['mmsi'],
            'name': v['name'],
            'lat': v['lat'],
            'lon': v['lon'],
            'type_name': v['type_name'],
            'speed': v['speed'],
        }
        for v in vessel_list if v.get('suspicious')
    ]

    period_snapshot = {
        'date': today_str,
        'period': period,
        'period_key': period_key,
        'timestamp': now_str,
        'stats': {
            'total_vessels': stats['total_vessels'],
            'fishing_vessels': stats['fishing_vessels'],
            'suspicious_count': stats['suspicious_count'],
            'avg_speed': stats['avg_speed'],
            'by_type': stats['by_type'],
            'in_fishing_hotspots': stats.get('in_fishing_hotspots', {}),
        },
        'suspicious_vessels': suspicious_vessels,
    }

    ais_history = load_json(AIS_HISTORY_FILE, [], expect_type=list)

    # 同一時段（date + period）多次執行只保留最新一筆
    ais_history = [s for s in ais_history if s.get('period_key', s.get('date')) != period_key]
    ais_history.append(period_snapshot)

    # 保留最近 360 筆（90 天 × 4 筆/天）
    ais_history = ais_history[-AIS_HISTORY_MAX_ENTRIES:]
    atomic_write_json(AIS_HISTORY_FILE, ais_history)
    print(f"  📅 歷史快照已更新: {AIS_HISTORY_FILE} ({len(ais_history)} 筆, period={period:02d}h)")

    # 2c. AIS 軌跡歷史（記錄大陸漁船 + 可疑船位置，供動畫播放）
    # Frontend payload optimization: round coordinates to ~1m precision and
    # speed/heading to 1 decimal. This file is served to the browser (~30 MB),
    # so trimming float precision meaningfully shrinks it without affecting the
    # km-scale animation/detection. The per-vessel `suspicious` flag is omitted —
    # threat scoring now lives in analyze_suspicious.py → data.json, and the
    # frontend resolves suspicion from that set (see docs/ais-animation.html).
    track_vessels = [
        {
            'mmsi': v['mmsi'],
            'name': v['name'],
            'lat': round(v['lat'], 5),
            'lon': round(v['lon'], 5),
            'speed': round(v['speed'], 1),
            'heading': round(v['heading'], 1),
            'type_name': v['type_name'],
            # Compact anchoring flag — only emitted when the reported AIS
            # navigational status is "at anchor" (1) or "moored" (5). Lets the
            # frontend animation classify anchoring separately. Omitted otherwise
            # to keep this browser-served file small.
            **({'anc': 1} if str(v.get('nav_status', '')) in ('1', '5') else {}),
            # 公務船旗標 — 供前端動畫/軌跡特別標示中國公務船(海警/海巡/海救)
            **({'gov': v['gov_type']} if v.get('gov_type') else {}),
            # 公務船候選（純數字船名＋中國MID）— 保留航跡以累積人工檢視證據
            **({'cand': 1} if v.get('gov_candidate') else {}),
            # 定位時刻落後快照的秒數（航跡預測/SAR 比對用；見 trajectory_core）
            **_rt_field(v, now_epoch),
        }
        for v in vessel_list
        if is_cn_fishing_vessel(v.get('name')) or v.get('suspicious')
        or v.get('gov_type') or v.get('gov_candidate')
    ]

    track_entry = {
        'timestamp': now_str,
        'period_key': period_key,
        'vessel_count': len(track_vessels),
        'vessels': track_vessels,
    }

    track_history = load_json(AIS_TRACK_FILE, [], expect_type=list)

    track_history.append(track_entry)
    track_history = trim_track_history(track_history, AIS_TRACK_MAX_ENTRIES,
                                       AIS_TRACK_MAX_DAYS)
    # Compact JSON: file is large, whitespace adds ~40% overhead
    atomic_write_json(AIS_TRACK_FILE, track_history, compact=True)
    print(f"  🎬 軌跡歷史已更新: {AIS_TRACK_FILE} ({len(track_history)} 筆, {len(track_vessels)} 艘船)")

    # 歸檔 delta：把本輪 track_entry 寫成單行 JSONL，供 workflow append 進 ais-archive 分支。
    with open(AIS_TRACK_DELTA_FILE, 'w', encoding='utf-8') as f:
        f.write(json.dumps(track_entry, ensure_ascii=False, separators=(',', ':')) + '\n')

    # 2c-1. 動畫專用精簡檔（僅最近 7 天）— 動畫頁載入加速
    anim_cutoff = (datetime.now(timezone.utc) - timedelta(days=AIS_TRACK_ANIMATION_DAYS)).isoformat()
    anim_history = [e for e in track_history if e.get('timestamp', '') >= anim_cutoff]
    atomic_write_json(AIS_TRACK_ANIMATION_FILE, anim_history, compact=True)
    print(f"  🎬 動畫軌跡已更新: {AIS_TRACK_ANIMATION_FILE} ({len(anim_history)} 筆, 近 {AIS_TRACK_ANIMATION_DAYS} 天)")

    # 2d. 商船/油輪軌跡歷史 (Tier-2: cargo, tanker, LNG, 身分變更船舶)
    # 載入近 7 天有身分變更的 MMSI
    identity_mmsis = set()
    id_events = load_json(IDENTITY_EVENTS_FILE, [], expect_type=list)
    if id_events:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
        try:
            identity_mmsis = {
                e['mmsi'] for e in id_events
                if e.get('timestamp', '') >= cutoff
            }
        except (TypeError, KeyError) as e:
            print(f"⚠️ 解析 {IDENTITY_EVENTS_FILE} 身分事件失敗: {e}")

    # 已在 tier-1 的 MMSI
    tier1_mmsis = {v['mmsi'] for v in track_vessels}

    commercial_vessels = [
        {
            'mmsi': v['mmsi'],
            'name': v['name'],
            'lat': v['lat'],
            'lon': v['lon'],
            'speed': v['speed'],
            'heading': v['heading'],
            'type_name': v['type_name'],
            **({'anc': 1} if str(v.get('nav_status', '')) in ('1', '5') else {}),
            **_rt_field(v, now_epoch),
        }
        for v in vessel_list
        if v['mmsi'] not in tier1_mmsis
        and (v.get('type_name') in ('cargo', 'tanker', 'lng')
             or v['mmsi'] in identity_mmsis)
    ]

    commercial_entry = {
        'timestamp': now_str,
        'period_key': period_key,
        'vessel_count': len(commercial_vessels),
        'vessels': commercial_vessels,
    }

    commercial_history = load_json(AIS_TRACK_COMMERCIAL_FILE, [], expect_type=list)

    commercial_history.append(commercial_entry)
    commercial_history = trim_track_history(commercial_history,
                                            AIS_TRACK_COMMERCIAL_MAX_ENTRIES,
                                            AIS_TRACK_COMMERCIAL_MAX_DAYS)
    # Compact JSON (see tier-1 note)
    atomic_write_json(AIS_TRACK_COMMERCIAL_FILE, commercial_history, compact=True)
    print(f"  🚢 商船軌跡已更新: {AIS_TRACK_COMMERCIAL_FILE} ({len(commercial_history)} 筆, {len(commercial_vessels)} 艘船)")

    # 歸檔 delta（tier-2）：同上，供 workflow append 進 ais-archive 分支。
    with open(AIS_TRACK_COMMERCIAL_DELTA_FILE, 'w', encoding='utf-8') as f:
        f.write(json.dumps(commercial_entry, ensure_ascii=False, separators=(',', ':')) + '\n')

    # 3. 更新 Dashboard 資料（與 generate_dashboard.py 格式一致）
    existing = load_json(DASHBOARD_FILE, {}, expect_type=dict)

    existing['updated_at'] = now_str
    existing['ais_snapshot'] = {
        'updated_at': now_str,
        'source': 'MPB_geojsonais',
        'ais_data': stats,
        'vessels': vessel_list,
    }

    atomic_write_json(DASHBOARD_FILE, existing)
    print(f"  📊 Dashboard 已更新: {DASHBOARD_FILE}")


# --- 主程式 ---

def main():
    print(f"{'='*50}")
    print(f"  航港局 AIS 船位收集 (MPB 端點)")
    print(f"  {datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} UTC")
    print(f"{'='*50}\n")

    vessels = collect_ais_data()
    stats = analyze_data(vessels)
    save_all(vessels, stats)

    print(f"\n{'='*50}")
    print(f"  ✅ 完成")
    print(f"  船舶總數: {stats['total_vessels']}")
    print(f"  漁船: {stats['fishing_vessels']}")
    print(f"  可疑: {stats['suspicious_count']}")
    print(f"  平均航速: {stats['avg_speed']} kn")
    print(f"  類型分布: {stats['by_type']}")
    print(f"{'='*50}")


if __name__ == '__main__':
    main()

