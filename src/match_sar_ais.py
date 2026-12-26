#!/usr/bin/env python3
"""
================================================================================
SAR × 本地 AIS 重比對 — Local AIS re-matching for GFW dark detections
================================================================================

GFW 的 matched/unmatched 標記是用他們自己的 AIS 來源做的；航港局 AIS 在
台海近岸密度更高。本模組把 GFW 標為 unmatched（暗船）的 SAR 偵測點，
拿本地 AIS 軌跡重新比對一次，刪掉假暗船，並產出可直接分析的輸出層。

方法（對應 CSIS/學界 SAR-AIS matching 慣例）：
1. **固定設施過濾** — 風機、養殖平台常被 SAR 偵測成船。除可選的
   data/fixed_infrastructure.json 靜態遮罩外，內建「重現性啟發式」：
   同一 0.01° 網格在資料窗內 ≥ INFRA_MIN_DATES 個不同日期都有暗偵測
   → 判定為固定設施（船不會天天停在同個 SAR 網格）。
2. **時間內插（dead reckoning）** — SAR 成像是瞬時的、AIS 回報有間隔
   （本管線 2h 快照）。比對前先把 AIS 軌跡推算到 SAR 過境時刻：
   兩側都有點→時間加權內插；只有單側→以航速航向做航位推算。
   GFW SAR 為 Sentinel-1，未帶 timestamp 時以台灣經度的固定過境窗
   （ascending ≈ 09:50 UTC、descending ≈ 21:55 UTC）當候選成像時刻。
3. **動態匹配半徑** — 門檻 = 基礎誤差（SAR 定位誤差 + 4wings HIGH 網格
   量化誤差 + AIS 定位誤差）+ 機動不確定性（航速 × 時距 × 係數），
   夾在 [MIN_GATE_KM, MAX_GATE_KM]；不用固定半徑。
4. **一對一指派** — 多船密集區以每個過境（date × pass）為單位做
   偵測點↔船舶的指派：有 scipy 用匈牙利演算法（linear_sum_assignment），
   否則退回全域成本排序的貪婪最近鄰 + gating，避免一對多誤配。
5. **船長交叉驗證** — 偵測點帶 SAR 估計船長且 AIS 側查得到登記船長時，
   差異過大標記 length_mismatch（AIS 身分冒用線索）。目前的
   sar-presence 日彙整資料集不帶船長，此檢查在資料到位前自然為空。
6. **輸出層** — 殘餘暗船 0.1° 密度網格（熱圖用）+ 按海域法域
   （12浬 / 24浬鄰接區 / EEZ）與方位子區域的每日時間序列
   （raw 與 screened 兩條，可直接接 changepoint detection）。

輸入：
  data/sar_detections.json       全量暗偵測點（fetch_gfw_data.py 產出）
                                 缺檔時退回 dark_vessels.json 的 dark_details
  docs/ais_track_history.json    tier-1 AIS 軌跡（14 天）
  data/ais_track_commercial.json tier-2 AIS 軌跡（28 天；退回 docs/ 舊位置）
  data/ais_snapshot.json         最新 AIS 快照（補最後位置）
  data/fixed_infrastructure.json 可選固定設施遮罩
                                 [{"lat","lon","radius_km"?}, ...] 或
                                 {"points":[...]}（例如 GFW fixed
                                 infrastructure 資料集匯出）

輸出：data/sar_ais_matches.json
================================================================================
"""

import math
import os
import re
import sys
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from geo_utils import haversine_km
from io_utils import atomic_write_json, load_json
import geofence
from trajectory_core import destination_point, point_epoch, record_time_epoch
import trajectory_model

# =============================================================================
# 設定
# =============================================================================

DATA_DIR = Path("data")
DOCS_DIR = Path("docs")

SAR_DETECTIONS_PATH = DATA_DIR / 'sar_detections.json'
DARK_VESSELS_PATH = DATA_DIR / 'dark_vessels.json'          # 降級來源
TIER1_PATH = DOCS_DIR / 'ais_track_history.json'
TIER2_PATHS = (DATA_DIR / 'ais_track_commercial.json',
               DOCS_DIR / 'ais_track_commercial.json')       # 後者為舊位置
SNAPSHOT_PATH = DATA_DIR / 'ais_snapshot.json'
FIXED_INFRA_PATH = DATA_DIR / 'fixed_infrastructure.json'
S1_PASS_TIMES_PATH = DATA_DIR / 's1_pass_times.json'
DETECTION_HISTORY_PATH = DATA_DIR / 'sar_detection_history.json'
OUTPUT_PATH = DATA_DIR / 'sar_ais_matches.json'

# Sentinel-1 固定過境窗（UTC 時 · 分）：台灣經度（~120°E，LST≈UTC+8）
#   ascending  節點 18:00 LST → ~09:50 UTC
#   descending 節點 06:00 LST → ~21:55 UTC（同一 UTC 日）
# 這是 fallback — fetch_s1_passes.py（NASA CMR / Earthdata）產出的
# data/s1_pass_times.json 有該日期的「實際」成像時刻時優先使用。
S1_PASS_TIMES_UTC = (
    ('ascending', 9, 50),
    ('descending', 21, 55),
)

# Sentinel-2（光學，--source optical）：白天只有一個過境。CDSE 產品實測（2026-12）：
# 相對軌道 R046（台灣本島西側／高雄）02:31 UTC、R089（澎湖、東沙）02:41 UTC →
# 取中間 02:36，兩側誤差各 5 分鐘（10kn 船 ~1.5km，在 r90 門檻內）。
S2_PASS_TIMES_UTC = (
    ('s2', 2, 36),
)

# --source 對應的輸入／輸出（SAR 是預設，維持原檔名）
SOURCES = {
    'sar': {
        'detections': DATA_DIR / 'sar_detections.json',
        'history': DATA_DIR / 'sar_detection_history.json',
        'output': DATA_DIR / 'sar_ais_matches.json',
        'fixed_passes': S1_PASS_TIMES_UTC,
        'use_pass_table': True,
        'label': 'SAR（Sentinel-1）',
    },
    'optical': {
        'detections': DATA_DIR / 'optical_detections.json',
        'history': DATA_DIR / 'optical_detection_history.json',
        'output': DATA_DIR / 'optical_ais_matches.json',
        'fixed_passes': S2_PASS_TIMES_UTC,
        'use_pass_table': False,
        'label': '光學（Sentinel-2）',
    },
}

# 誤差模型（公里）
SAR_POS_ERROR_KM = 0.5        # Sentinel-1 幾何定位誤差（數百公尺級）
GRID_QUANT_ERROR_KM = 0.8     # 4wings HIGH（0.01°）網格中心量化誤差（半格對角）
AIS_POS_ERROR_KM = 0.1        # AIS/GNSS 定位誤差
BASE_ERROR_KM = SAR_POS_ERROR_KM + GRID_QUANT_ERROR_KM + AIS_POS_ERROR_KM

# 動態 gate：BASE + 機動不確定性(航速×時距×係數)，夾在 [MIN, MAX]
MIN_GATE_KM = 1.5
MAX_GATE_KM = 10.0
UNC_FRAC_INTERPOLATED = 0.35  # 兩側內插：偏差主要來自轉向，取較小係數
UNC_FRAC_DEAD_RECKON = 0.5    # 單側航位推算：航向/航速漂移
UNC_FRAC_UNKNOWN_HDG = 1.0    # 航向不明的移動船：整段航程都是不確定圈
STATIONARY_UNC_KM = 0.3       # 錨泊/靜止船的迴旋半徑
STATIONARY_SPEED_KN = 0.5

MAX_DT_HOURS = 3.0            # AIS 點與 SAR 時刻的最大時距（超過不推算）
KN_TO_KMH = 1.852

# 指派時的成本上限（cost = 距離 / 門檻）：超過門檻一半的配對寧可判暗。
# 比對模擬（eval_trajectory sim，2026-10-28，真實快照當偵測、20% 暗船）val／test 一致：
#   配錯船 7.4→5.5% / 12.0→9.0%、暗船被他船認領 10.9→7.9% / 18.4→13.3%，配對正確持平
#   （12.1→11.9% / 18.2→18.2%）；代價是真船被判暗 +2~3 個百分點（原本配錯船的那些）。
# 匈牙利法沒有「判暗」選項時會盡量讓每個偵測都配到船（寧可配錯），所以另給每個偵測
# 一個成本 = 上限的虛擬「暗船」欄。沿航向的橢圓門檻實測沒有差別，沒有採用。
MAX_MATCH_COST = 0.5

# 近似平手的配對只標註、不改判：配到的船之外，若另一艘船的成本只差 <此值，這筆
# 配對標 ambiguous（rematched[].ambiguous、summary.rematched_ambiguous）。逐時資料
# 的比對模擬（2026-12-26，test）把近似平手留成「未定」時，配錯船 32→8%、暗船被他船
# 認領 52→18%，但約 40% 的偵測會變成未定 —— 那需要地圖上第三種狀態，前端還沒有。
# 所以先只記錄：rematched／residual 的分法與既有數字不變，累積幾週真實資料後再決定
# 要不要改判。
AMBIGUITY_MARGIN = 0.1

# 固定設施重現性啟發式（跨執行歷史）
#   單一 30 天 GFW 彙整窗內，暗偵測座標為全精度、每格幾乎不重現（實測 1040
#   筆 = 1040 個相異 0.01° 格），時間重現訊號等於不存在。真正能區分固定設施
#   的是「同一位置在多個 S1 過境日反覆出現」——這需要跨 cron 執行累積
#   （data/sar_detection_history.json）。風機/平台被 S1 反覆拍到；過境型暗船不會。
INFRA_CELL_DEG = 0.03         # 粗網格：S1 定位誤差 ~0.5km ≪ 0.03°(~3km)，
                             # 跨過境同一設施的偵測質心會落回同一格
INFRA_MIN_DATES = 3           # 同格 ≥3 個不同過境日 → 固定設施（90 天窗內真設施必達）
HISTORY_RETENTION_DAYS = 90   # 偵測歷史保留天數（跨執行累積）
FIXED_INFRA_MASK_KM = 1.0     # 靜態遮罩點的預設半徑

# 輸出層
DENSITY_CELL_DEG = 0.1        # 熱圖密度網格
CANDIDATE_CELL_DEG = 0.3      # 候選船空間索引網格（>MAX_GATE_KM×2）
MAX_REMATCH_DETAILS = 500
MAX_RESIDUAL_DETAILS = 1200
MAX_INFRA_DETAILS = 400          # 固定設施「重現格中心」清單上限
MAX_INFRA_POINT_DETAILS = 1200   # 固定設施「逐筆偵測」清單上限（前端卡片判決用）

# 船長交叉驗證
LENGTH_MISMATCH_FRAC = 0.35   # 相對差 >35%
LENGTH_MISMATCH_MIN_M = 30.0  # 且絕對差 >30m 才標記

ZONE_KEYS = ('internal_waters', 'territorial_sea', 'contiguous_zone',
             'eez', 'high_seas', 'unknown')
WITHIN_24NM_ZONES = ('internal_waters', 'territorial_sea', 'contiguous_zone')

SUB_ZONES = {
    "north": {"name": "東海 / 北方", "lat_min": 26.0, "lat_max": 34.0,
              "lon_min": 122.0, "lon_max": 130.5},
    "east": {"name": "台灣東部", "lat_min": 22.0, "lat_max": 25.5,
             "lon_min": 121.5, "lon_max": 124.0},
    "south": {"name": "南海北部", "lat_min": 15.0, "lat_max": 23.0,
              "lon_min": 110.0, "lon_max": 118.0},
    "west": {"name": "台灣海峽", "lat_min": 23.5, "lat_max": 26.5,
             "lon_min": 118.0, "lon_max": 122.0},
}


# =============================================================================
# 基礎工具
# =============================================================================

def parse_ts(value):
    """ISO 8601 → epoch 秒（UTC）。無效回傳 None。"""
    if not value or not isinstance(value, str):
        return None
    s = value.strip()
    if s.endswith('Z'):
        s = s[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def gate_km(unc_extra_km):
    """動態匹配半徑：基礎誤差 + 機動不確定性，夾在 [MIN, MAX]。"""
    return max(MIN_GATE_KM, min(MAX_GATE_KM, BASE_ERROR_KM + unc_extra_km))


def _valid_heading(h):
    return isinstance(h, (int, float)) and 0.0 <= h < 360.0


def estimate_position(points, t_epoch):
    """把一艘船的 AIS 軌跡推算到 t_epoch 時刻。

    points: [(t, lat, lon, speed_kn, heading)]，依 t 排序。
    回傳 dict {lat, lon, speed_kn, dt_h, unc_extra_km, method}；
    無法推算（最近點超過 MAX_DT_HOURS）回傳 None。
    method ∈ interpolated / dead_reckoning / hold
    """
    if not points:
        return None
    times = [p[0] for p in points]
    i = bisect_left(times, t_epoch)
    prev = points[i - 1] if i > 0 else None
    nxt = points[i] if i < len(points) else None

    # 兩側都有點且間隔合理 → 時間加權內插
    if prev is not None and nxt is not None:
        gap_h = (nxt[0] - prev[0]) / 3600.0
        if gap_h <= 2 * MAX_DT_HOURS and gap_h > 0:
            w = (t_epoch - prev[0]) / (nxt[0] - prev[0])
            lat = prev[1] + w * (nxt[1] - prev[1])
            lon = prev[2] + w * (nxt[2] - prev[2])
            dt_near_h = min(t_epoch - prev[0], nxt[0] - t_epoch) / 3600.0
            speed = max(prev[3] or 0.0, nxt[3] or 0.0)
            unc = UNC_FRAC_INTERPOLATED * speed * KN_TO_KMH * dt_near_h
            return {'lat': lat, 'lon': lon, 'speed_kn': speed,
                    'dt_h': dt_near_h, 'unc_extra_km': unc,
                    'method': 'interpolated'}

    # 單側 → 取時間上較近的一點做航位推算
    cand = None
    for p in (prev, nxt):
        if p is None:
            continue
        if cand is None or abs(p[0] - t_epoch) < abs(cand[0] - t_epoch):
            cand = p
    if cand is None:
        return None
    dt_s = t_epoch - cand[0]
    dt_h = abs(dt_s) / 3600.0
    if dt_h > MAX_DT_HOURS:
        return None

    speed = cand[3] or 0.0
    heading = cand[4]
    if speed < STATIONARY_SPEED_KN:
        return {'lat': cand[1], 'lon': cand[2], 'speed_kn': speed,
                'dt_h': dt_h, 'unc_extra_km': STATIONARY_UNC_KM,
                'method': 'hold'}
    if not _valid_heading(heading):
        # 在動但不知道往哪 → 位置不動、不確定圈涵蓋整段可能航程
        return {'lat': cand[1], 'lon': cand[2], 'speed_kn': speed,
                'dt_h': dt_h,
                'unc_extra_km': UNC_FRAC_UNKNOWN_HDG * speed * KN_TO_KMH * dt_h,
                'method': 'hold'}

    dist = speed * KN_TO_KMH * dt_h
    bearing = heading if dt_s >= 0 else (heading + 180.0) % 360.0
    lat, lon = destination_point(cand[1], cand[2], bearing, dist)
    unc = UNC_FRAC_DEAD_RECKON * speed * KN_TO_KMH * dt_h
    return {'lat': lat, 'lon': lon, 'speed_kn': speed,
            'dt_h': dt_h, 'unc_extra_km': unc, 'method': 'dead_reckoning'}


# =============================================================================
# 資料載入
# =============================================================================

def load_dark_detections(path=None):
    """載入 GFW 標為 unmatched 的偵測點。

    優先讀全量 sar_detections.json；缺檔時退回 dark_vessels.json 的
    dark_details（僅 400 筆樣本、座標 0.01° 捨入 — 標記 degraded）。
    回傳 (records, source_label)。
    """
    data = load_json(path or SAR_DETECTIONS_PATH, None, expect_type=dict)
    if data and isinstance(data.get('dark_detections'), list):
        recs = [r for r in data['dark_detections']
                if isinstance(r, dict) and r.get('date')
                and r.get('lat') is not None and r.get('lon') is not None]
        return recs, Path(path or SAR_DETECTIONS_PATH).stem

    if path is not None and Path(path) != SAR_DETECTIONS_PATH:
        return [], 'none'      # 光學沒有 dark_vessels.json 那種降級樣本
    fallback = load_json(DARK_VESSELS_PATH, None, expect_type=dict)
    if fallback:
        details = ((fallback.get('regions') or {}).get('taiwan_region') or {}) \
            .get('dark_details') or []
        recs = [r for r in details
                if isinstance(r, dict) and r.get('date')
                and r.get('lat') is not None and r.get('lon') is not None]
        if recs:
            print("⚠️ 找不到 sar_detections.json，退回 dark_vessels.json 的 "
                  f"dark_details 樣本（{len(recs)} 筆，精度受限）")
            return recs, 'dark_vessels_fallback'
    return [], 'none'


_VOLTAGE_NAME_RE = re.compile(r'\d+(\.\d+)?V$')
_PCT_TAIL_RE = re.compile(r'\d+%$')


def is_nonvessel_ais(mmsi, name):
    """AtoN / 浮標 / 漁網信標等非船舶 AIS 發射器（與 analyze_suspicious 的
    排除規則一致）。這類目標太小不會是 SAR 偵測到的物體，若拿來當比對
    候選，會把真暗船誤判成已比對而漏掉。"""
    m = str(mmsi or '')
    n = (name or '').upper()
    return (m.startswith('9') or m.startswith('898')
            or '%' in n or 'BUOY' in n
            or bool(_VOLTAGE_NAME_RE.search(n)))


def load_ais_tracks():
    """合併 tier-1 / tier-2 軌跡 + 最新快照 → 每船時間排序的點列。

    回傳 dict: mmsi -> {'name', 'type_name', 'points': [(t, lat, lon,
    speed_kn, heading)]}。非船舶 AIS 發射器（浮標/信標）不納入。
    """
    tracks = {}

    def add_point(mmsi, name, type_name, t, lat, lon, speed, heading, gov=None):
        if is_nonvessel_ais(mmsi, name):
            return
        tr = tracks.get(mmsi)
        if tr is None:
            tr = {'name': name or '', 'type_name': type_name or 'unknown',
                  'gov': None, 'points': []}
            tracks[mmsi] = tr
        else:
            if name:
                tr['name'] = name
            if type_name:
                tr['type_name'] = type_name
        if gov:
            tr['gov'] = gov
        tr['points'].append((t, lat, lon, speed, heading))

    tier_paths = [TIER1_PATH]
    for p in TIER2_PATHS:
        if p.exists():
            tier_paths.append(p)
            break

    for path in tier_paths:
        entries = load_json(path, [], expect_type=list)
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            t = parse_ts(entry.get('timestamp'))
            if t is None:
                continue
            for v in entry.get('vessels', []):
                lat, lon = v.get('lat'), v.get('lon')
                mmsi = v.get('mmsi')
                if mmsi is None or lat is None or lon is None:
                    continue
                # entry 時刻是抓取時刻；`rt` 還原成船的定位時刻
                add_point(str(mmsi), v.get('name'), v.get('type_name'),
                          point_epoch(t, v),
                          float(lat), float(lon),
                          float(v.get('speed') or 0.0), v.get('heading'),
                          v.get('gov'))

    snap = load_json(SNAPSHOT_PATH, {}, expect_type=dict)
    for v in snap.get('vessels', []):
        # 快照帶完整 Record_Time（台灣時間）；缺值才退回抓取時刻
        t = record_time_epoch(v.get('record_time')) or parse_ts(v.get('last_update'))
        lat, lon = v.get('lat'), v.get('lon')
        mmsi = v.get('mmsi')
        if t is None or mmsi is None or lat is None or lon is None:
            continue
        add_point(str(mmsi), v.get('name'), v.get('type_name'), t,
                  float(lat), float(lon),
                  float(v.get('speed') or 0.0), v.get('heading'),
                  v.get('gov_type'))

    # 排序 + 去除同時刻重複點
    for tr in tracks.values():
        pts = sorted(tr['points'], key=lambda p: p[0])
        deduped = []
        for p in pts:
            if deduped and abs(p[0] - deduped[-1][0]) < 1.0:
                continue
            deduped.append(p)
        tr['points'] = deduped
    return tracks


def load_fixed_infra_mask():
    """可選的靜態固定設施遮罩點（GFW fixed infrastructure 匯出等）。"""
    data = load_json(FIXED_INFRA_PATH, None)
    if data is None:
        return []
    points = data.get('points') if isinstance(data, dict) else data
    mask = []
    for p in points or []:
        if not isinstance(p, dict):
            continue
        lat, lon = p.get('lat'), p.get('lon')
        if lat is None or lon is None:
            continue
        mask.append((float(lat), float(lon),
                     float(p.get('radius_km') or FIXED_INFRA_MASK_KM)))
    return mask


# =============================================================================
# 固定設施過濾
# =============================================================================

def infra_cell(lat, lon):
    return (round(lat / INFRA_CELL_DEG), round(lon / INFRA_CELL_DEG))


def _cell_key(ci, cj):
    return f"{ci},{cj}"


def _parse_cell_key(key):
    ci, cj = key.split(',')
    return (int(ci), int(cj))


def update_detection_history(history, dark_records, now_epoch,
                            retention_days=HISTORY_RETENTION_DAYS):
    """把當下暗偵測併入跨執行的偵測歷史，去重日期並裁掉超期舊日期。

    history / 回傳結構：
      {'updated_at', 'cell_deg', 'retention_days', 'cells': {'ci,cj': [dates]}}
    純函式（不做 I/O），便於測試。GFW 彙整窗每次會重送已見日期，故用集合去重。
    """
    cells = {}
    src = (history or {}).get('cells') or {}
    for key, dates in src.items():
        if isinstance(dates, list):
            cells[key] = set(d for d in dates if isinstance(d, str))

    for r in dark_records:
        key = _cell_key(*infra_cell(r['lat'], r['lon']))
        cells.setdefault(key, set()).add(r['date'])

    # 裁切：保留 now 之前 retention_days 內的日期；空格刪除
    cutoff = now_epoch - retention_days * 86400
    trimmed = {}
    for key, dates in cells.items():
        kept = sorted(d for d in dates
                      if (parse_ts(f"{d}T00:00:00+00:00") or 0) >= cutoff)
        if kept:
            trimmed[key] = kept

    return {
        'updated_at': datetime.fromtimestamp(now_epoch, tz=timezone.utc)
        .isoformat().replace('+00:00', 'Z'),
        'cell_deg': INFRA_CELL_DEG,
        'retention_days': retention_days,
        'cells': trimmed,
    }


def recurring_cells_from_history(history, min_dates=INFRA_MIN_DATES):
    """從跨執行偵測歷史取出重現格：≥ min_dates 個不同過境日 → 固定設施。
    回傳 {(ci, cj): sorted dates}。"""
    out = {}
    for key, dates in ((history or {}).get('cells') or {}).items():
        if isinstance(dates, list) and len(set(dates)) >= min_dates:
            out[_parse_cell_key(key)] = sorted(set(dates))
    return out


def detect_infrastructure_cells(dark_records):
    """單一窗內的重現性判準（歷史缺席時的退回；合成測試用）：同一粗網格
    在 ≥ INFRA_MIN_DATES 個不同日期都有暗偵測 → 固定設施。回傳 {cell: sorted dates}。
    正式管線改用 recurring_cells_from_history（跨執行歷史）——單窗內幾乎不重現。"""
    cell_dates = defaultdict(set)
    for r in dark_records:
        cell_dates[infra_cell(r['lat'], r['lon'])].add(r['date'])
    return {c: sorted(ds) for c, ds in cell_dates.items()
            if len(ds) >= INFRA_MIN_DATES}


def build_infra_filter(dark_records, static_mask, recurring=None):
    """回傳 (is_infra(rec) -> reason|None, infra_cells dict)。

    is_infra 回傳命中來源標籤 'recurrence'（歷史重現格）/ 'mask'（靜態遮罩），
    未命中回傳 None。字串為 truthy、None 為 falsy，故沿用 `if is_infra(r)` 的呼叫。
    recurring: {(ci,cj): dates} 跨執行歷史重現格。正式管線傳入此參數；
    None 時退回單窗 detect_infrastructure_cells（保留既有合成測試路徑）。
    """
    infra_cells = (recurring if recurring is not None
                   else detect_infrastructure_cells(dark_records))

    # 靜態遮罩粗網格索引（半徑通常 ~1km，0.1° 桶即可）
    mask_grid = defaultdict(list)
    for lat, lon, radius in static_mask:
        mask_grid[(round(lat, 1), round(lon, 1))].append((lat, lon, radius))

    def is_infra(rec):
        if infra_cell(rec['lat'], rec['lon']) in infra_cells:
            return 'recurrence'
        if mask_grid:
            base_lat, base_lon = round(rec['lat'], 1), round(rec['lon'], 1)
            for dlat in (-0.1, 0.0, 0.1):
                for dlon in (-0.1, 0.0, 0.1):
                    key = (round(base_lat + dlat, 1), round(base_lon + dlon, 1))
                    for lat, lon, radius in mask_grid.get(key, ()):
                        if haversine_km(rec['lat'], rec['lon'], lat, lon) <= radius:
                            return 'mask'
        return None

    return is_infra, infra_cells


# =============================================================================
# 過境時刻與指派
# =============================================================================

def load_s1_pass_table(path=S1_PASS_TIMES_PATH):
    """讀 fetch_s1_passes.py 的輸出 → {date: [(label, t_epoch)]}。

    label 形如 'ascending·S1A'。檔案缺失/壞掉回傳空 dict（安全降級到
    固定過境窗）。
    """
    data = load_json(path, None, expect_type=dict)
    if not data or not isinstance(data.get('passes'), dict):
        return {}
    table = {}
    for date, entries in data['passes'].items():
        out = []
        for e in entries or []:
            if not isinstance(e, dict) or not e.get('time'):
                continue
            t = parse_ts(f"{date}T{e['time']}+00:00")
            if t is None:
                continue
            direction = e.get('direction') or 'unknown'
            plat = e.get('platform') or ''
            label = f"{direction}·{plat}" if plat else direction
            out.append((label, t))
        if out:
            table[date] = out
    return table


def pass_candidates(rec, pass_table=None, fixed_passes=S1_PASS_TIMES_UTC):
    """一筆偵測的候選成像時刻 [(pass_label, t_epoch)]。

    優先序：記錄自帶 timestamp > 該日期的 CMR 實際過境時刻
    （data/s1_pass_times.json）> 固定 Sentinel-1 過境窗。
    """
    ts = rec.get('timestamp')
    if ts:
        t = parse_ts(ts)
        if t is not None:
            return [('exact', t)]
    if pass_table:
        real = pass_table.get(rec.get('date'))
        if real:
            return list(real)
    out = []
    for label, hh, mm in fixed_passes:
        t = parse_ts(f"{rec['date']}T{hh:02d}:{mm:02d}:00+00:00")
        if t is not None:
            out.append((label, t))
    return out


def _cand_cell(lat, lon):
    return (int(math.floor(lat / CANDIDATE_CELL_DEG)),
            int(math.floor(lon / CANDIDATE_CELL_DEG)))


def track_group(tr):
    """trajectory_model 的船種群組（快取在 track dict 上）。"""
    g = tr.get('group')
    if g is None:
        g = trajectory_model.type_group(tr.get('type_name'), tr.get('gov'), tr.get('name'))
        tr['group'] = g
    return g


def estimate_track(tr, t_epoch, motion_params=None):
    """單船推算：有 motion_params 用 trajectory_model，否則用 estimate_position。"""
    if motion_params is not None:
        return trajectory_model.estimate_position(tr['points'], t_epoch,
                                                  track_group(tr), motion_params)
    return estimate_position(tr['points'], t_epoch)


def estimates_for_time(tracks, t_epoch, motion_params=None):
    """全船隊推算到 t_epoch，回傳 (est: mmsi->estimate, grid 空間索引)。

    motion_params（data/trajectory_params.json）存在時改用
    trajectory_model.estimate_position：擬合的速度衰減 + 經驗 r90 門檻 +
    依 r90 收件（取代 MAX_DT_HOURS）。缺檔時維持原本的 estimate_position。"""
    est = {}
    grid = defaultdict(list)
    for mmsi, tr in tracks.items():
        e = estimate_track(tr, t_epoch, motion_params)
        if e is None:
            continue
        est[mmsi] = e
        grid[_cand_cell(e['lat'], e['lon'])].append(mmsi)
    return est, grid


def candidates_for_detection(rec, est, grid):
    """gating：回傳 [(cost, mmsi, dist_km, gate)]，cost = dist/gate ≤ 1。"""
    out = []
    ci, cj = _cand_cell(rec['lat'], rec['lon'])
    for di in (-1, 0, 1):
        for dj in (-1, 0, 1):
            for mmsi in grid.get((ci + di, cj + dj), ()):
                e = est[mmsi]
                dist = haversine_km(rec['lat'], rec['lon'], e['lat'], e['lon'])
                g = gate_km(e['unc_extra_km'])
                if dist <= g:
                    out.append((dist / g, mmsi, dist, g))
    return out


def solve_assignment(candidate_lists, max_cost=MAX_MATCH_COST):
    """每個過境群組內的偵測↔船一對一指派。

    candidate_lists: {det_idx: [(cost, mmsi, dist, gate)]}
    回傳 {det_idx: (cost, mmsi, dist, gate)}。成本 > max_cost 的候選先剔除。
    有 scipy 用匈牙利演算法（全域最小成本，每個偵測另有成本 max_cost 的判暗
    選項）；否則用全域成本排序貪婪最近鄰（依 cost 升冪，一船一偵測）。
    """
    pruned = {d: [c for c in cands if c[0] <= max_cost]
              for d, cands in candidate_lists.items()}
    try:
        return _solve_hungarian(pruned, dark_cost=max_cost)
    except ImportError:
        return _solve_greedy(pruned)


def runner_up_gap(cands, mmsi, cost, max_cost=MAX_MATCH_COST):
    """配到 mmsi（成本 cost）時，次佳的另一艘船成本高出多少；門檻內沒有別艘 → None。"""
    others = [c[0] for c in cands if c[1] != mmsi and c[0] <= max_cost]
    return round(min(others) - cost, 3) if others else None


def _solve_greedy(candidate_lists):
    pairs = []
    for det_idx, cands in candidate_lists.items():
        for cost, mmsi, dist, g in cands:
            pairs.append((cost, det_idx, mmsi, dist, g))
    pairs.sort(key=lambda p: p[0])
    used_det, used_ves = set(), set()
    result = {}
    for cost, det_idx, mmsi, dist, g in pairs:
        if det_idx in used_det or mmsi in used_ves:
            continue
        used_det.add(det_idx)
        used_ves.add(mmsi)
        result[det_idx] = (cost, mmsi, dist, g)
    return result


def _solve_hungarian(candidate_lists, dark_cost=None):
    import numpy as np
    from scipy.optimize import linear_sum_assignment

    det_ids = [d for d, c in candidate_lists.items() if c]
    if not det_ids:
        return {}
    vessels = sorted({mmsi for d in det_ids
                      for _, mmsi, _, _ in candidate_lists[d]})
    v_index = {m: j for j, m in enumerate(vessels)}
    BIG = 1e6
    n_ves = len(vessels)
    # dark_cost：每個偵測多一欄只屬於自己的「判暗」選項
    n_cols = n_ves + (len(det_ids) if dark_cost is not None else 0)
    cost = np.full((len(det_ids), n_cols), BIG)
    info = {}
    for i, d in enumerate(det_ids):
        if dark_cost is not None:
            cost[i, n_ves + i] = dark_cost
        for c, mmsi, dist, g in candidate_lists[d]:
            j = v_index[mmsi]
            if c < cost[i, j]:
                cost[i, j] = c
                info[(i, j)] = (c, mmsi, dist, g)
    rows, cols = linear_sum_assignment(cost)
    result = {}
    for i, j in zip(rows, cols):
        if j >= n_ves or cost[i, j] >= BIG:
            continue
        result[det_ids[i]] = info[(i, j)]
    return result


# =============================================================================
# 船長交叉驗證
# =============================================================================

def get_ais_length_m(profile):
    """從船舶 profile 取登記船長（公尺）。目前資料源不帶船長時回傳 None，
    欄位到位（dim_a/dim_b 或 length_m）後自動生效。"""
    if not isinstance(profile, dict):
        return None
    for key in ('length_m', 'length', 'last_length'):
        v = profile.get(key)
        if isinstance(v, (int, float)) and v > 0:
            return float(v)
    dim_a, dim_b = profile.get('dim_a'), profile.get('dim_b')
    if isinstance(dim_a, (int, float)) and isinstance(dim_b, (int, float)) \
            and dim_a + dim_b > 0:
        return float(dim_a + dim_b)
    return None


def check_length_mismatch(sar_length_m, ais_length_m):
    """SAR 估計船長 vs AIS 登記船長差異過大 → AIS 身分冒用線索。"""
    if not sar_length_m or not ais_length_m:
        return None
    diff = abs(sar_length_m - ais_length_m)
    frac = diff / max(sar_length_m, ais_length_m)
    return frac > LENGTH_MISMATCH_FRAC and diff > LENGTH_MISMATCH_MIN_M


# =============================================================================
# 輸出層
# =============================================================================

_zone_cache = {}


def classify_zone_cached(lat, lon):
    key = (round(lat, 2), round(lon, 2))
    z = _zone_cache.get(key)
    if z is None:
        z = geofence.classify_maritime_zone(lat, lon)['zone']
        _zone_cache[key] = z
    return z


def subzone_of(lat, lon):
    for zone_id, z in SUB_ZONES.items():
        if z['lat_min'] <= lat <= z['lat_max'] and \
                z['lon_min'] <= lon <= z['lon_max']:
            return zone_id
    return None


def build_density_grid(records):
    """殘餘暗船 0.1° 密度網格（熱圖用）：[{lat, lon, count}]。"""
    counts = defaultdict(int)
    for r in records:
        cell = (round(r['lat'] / DENSITY_CELL_DEG) * DENSITY_CELL_DEG,
                round(r['lon'] / DENSITY_CELL_DEG) * DENSITY_CELL_DEG)
        counts[cell] += 1
    return [{'lat': round(lat, 1), 'lon': round(lon, 1), 'count': c}
            for (lat, lon), c in sorted(counts.items(),
                                        key=lambda kv: -kv[1])]


def build_zone_series(all_dark, screened):
    """按法域與方位子區域的每日時間序列（raw + screened）。

    raw = 全部 GFW 暗偵測；screened = 過濾固定設施 + 本地重比對後的殘餘。
    可直接餵 changepoint detection。
    """
    dates = sorted({r['date'] for r in all_dark})
    d_index = {d: i for i, d in enumerate(dates)}
    n = len(dates)

    raw_total = [0] * n
    screened_total = [0] * n
    by_zone = {z: [0] * n for z in ZONE_KEYS}
    within_24nm = [0] * n
    raw_within_24nm = [0] * n
    by_subzone = {z: [0] * n for z in SUB_ZONES}

    for r in all_dark:
        i = d_index[r['date']]
        raw_total[i] += 1
        if classify_zone_cached(r['lat'], r['lon']) in WITHIN_24NM_ZONES:
            raw_within_24nm[i] += 1
    for r in screened:
        i = d_index[r['date']]
        screened_total[i] += 1
        zone = classify_zone_cached(r['lat'], r['lon'])
        by_zone[zone][i] += 1
        if zone in WITHIN_24NM_ZONES:
            within_24nm[i] += 1
        sz = subzone_of(r['lat'], r['lon'])
        if sz:
            by_subzone[sz][i] += 1

    return {
        'dates': dates,
        'raw_total': raw_total,
        'screened_total': screened_total,
        'raw_within_24nm': raw_within_24nm,
        'screened_within_24nm': within_24nm,
        'screened_by_zone': by_zone,
        'screened_by_subzone': by_subzone,
    }


# =============================================================================
# 主流程
# =============================================================================

def run_matching(dark_records, tracks, static_mask=(), profiles=None,
                 pass_table=None, recurring_cells=None, motion_params=None,
                 fixed_passes=S1_PASS_TIMES_UTC):
    """核心比對流程（純函式，便於測試）。回傳輸出 dict（不含 updated_at）。

    pass_table: {date: [(label, t_epoch)]} 實際過境時刻（CMR），
    None/缺日期時退回固定過境窗。
    recurring_cells: {(ci,cj): dates} 跨執行歷史重現格；None 時退回單窗判準。
    motion_params: trajectory_model.load_params() 的結果；None 時用原本的推算。
    """
    profiles = profiles or {}

    # 1. 固定設施過濾（歷史重現格 + 靜態遮罩；歷史缺席退回單窗）
    is_infra, infra_cells = build_infra_filter(dark_records, list(static_mask),
                                               recurring=recurring_cells)
    infra_recs, work_recs = [], []   # infra_recs: [(rec, reason)]
    for r in dark_records:
        reason = is_infra(r)
        if reason:
            infra_recs.append((r, reason))
        else:
            work_recs.append(r)

    # AIS 覆蓋範圍：早於本地軌跡起點的偵測無從驗證
    all_times = [p[0] for tr in tracks.values() for p in (tr['points'][:1] or ())]
    coverage_start = min(all_times) if all_times else None
    all_end = [tr['points'][-1][0] for tr in tracks.values() if tr['points']]
    coverage_end = max(all_end) if all_end else None

    # 2-4. 逐過境群組：內插 + 動態 gate + 一對一指派
    #    每筆偵測在其日期的每個過境窗各嘗試一次；同筆偵測兩窗都中時取
    #    cost 較低者（一船在同一過境窗內只能配一筆）。
    groups = defaultdict(list)   # (date, pass_label, t_epoch) -> [det_idx]
    in_coverage = set()
    for idx, r in enumerate(work_recs):
        for label, t in pass_candidates(r, pass_table, fixed_passes):
            if coverage_start is not None and t < coverage_start - 3600 * MAX_DT_HOURS:
                continue
            in_coverage.add(idx)
            groups[(r['date'], label, t)].append(idx)

    est_cache = {}
    proposals = []   # (cost, det_idx, mmsi, dist, gate, pass_label, t_epoch)
    for (date, label, t), det_ids in sorted(groups.items()):
        if t not in est_cache:
            est_cache = {t: estimates_for_time(tracks, t, motion_params)}  # 只留當前時刻
        est, grid = est_cache[t]
        cand_lists = {i: candidates_for_detection(work_recs[i], est, grid)
                      for i in det_ids}
        assigned = solve_assignment(cand_lists)
        for det_idx, (cost, mmsi, dist, g) in assigned.items():
            gap = runner_up_gap(cand_lists[det_idx], mmsi, cost)
            proposals.append((cost, det_idx, mmsi, dist, g, label, t, gap))

    # 合併兩個過境窗的提案：每筆偵測取最佳；同一 (船, 過境) 不得重複
    proposals.sort(key=lambda p: p[0])
    matched = {}          # det_idx -> proposal
    match_gap = {}        # det_idx -> 次佳差距（None = 門檻內只有一艘）
    used_vessel_pass = set()
    for cost, det_idx, mmsi, dist, g, label, t, gap in proposals:
        if det_idx in matched or (mmsi, t) in used_vessel_pass:
            continue
        matched[det_idx] = (cost, mmsi, dist, g, label, t)
        match_gap[det_idx] = gap
        used_vessel_pass.add((mmsi, t))

    # 5. 船長交叉驗證（偵測帶 SAR 船長且 AIS 側查得到船長時）
    length_checks = []
    for det_idx, (cost, mmsi, dist, g, label, t) in matched.items():
        sar_len = work_recs[det_idx].get('length_m')
        ais_len = get_ais_length_m(profiles.get(mmsi))
        verdict = check_length_mismatch(sar_len, ais_len)
        if verdict is None:
            continue
        length_checks.append({
            'mmsi': mmsi,
            'date': work_recs[det_idx]['date'],
            'sar_length_m': round(float(sar_len), 1),
            'ais_length_m': round(float(ais_len), 1),
            'mismatch': verdict,
        })

    # 分類結果集
    rematched, residual = [], []
    no_coverage = 0
    for idx, r in enumerate(work_recs):
        if idx in matched:
            cost, mmsi, dist, g, label, t = matched[idx]
            tr = tracks.get(mmsi) or {'points': []}
            e = estimate_track(tr, t, motion_params) or {}
            gap = match_gap.get(idx)
            rematched.append({
                'lat': r['lat'], 'lon': r['lon'], 'date': r['date'],
                'pass': label,
                'mmsi': mmsi,
                'name': tr.get('name', ''),
                'type_name': tr.get('type_name', 'unknown'),
                'distance_km': round(dist, 2),
                'gate_km': round(g, 2),
                'dt_minutes': round(e.get('dt_h', 0.0) * 60),
                'method': e.get('method', ''),
                'runner_up_gap': gap,
                'ambiguous': gap is not None and gap < AMBIGUITY_MARGIN,
            })
        else:
            entry = dict(r)
            entry['zone'] = classify_zone_cached(r['lat'], r['lon'])
            entry['in_ais_coverage'] = idx in in_coverage
            if idx not in in_coverage:
                no_coverage += 1
            residual.append(entry)

    # 固定設施逐筆清單（前端暗船卡片判決用；帶命中來源 reason）
    infrastructure = [
        {'lat': r['lat'], 'lon': r['lon'], 'date': r['date'],
         'detections': r.get('detections', 1), 'reason': reason}
        for r, reason in infra_recs
    ][:MAX_INFRA_POINT_DETAILS]

    zone_series = build_zone_series(dark_records, residual)
    density = build_density_grid(residual)
    # 輸出只留前 MAX_RESIDUAL_DETAILS 筆 → 先把最新的排前面（光學一個月有數萬筆，
    # 不排序的話截到的是 API 回傳順序，地圖上看到的會是任意舊日期）
    residual.sort(key=lambda e: e.get('date') or '', reverse=True)

    dark_total = len(dark_records)
    summary = {
        'dark_total': dark_total,
        'infrastructure_filtered': len(infra_recs),
        'infrastructure_cells_detected': len(infra_cells),
        'infra_source': 'history' if recurring_cells is not None else 'window',
        'in_ais_coverage': len(in_coverage),
        'no_ais_coverage': no_coverage,
        'rematched_local': len(rematched),
        # 近似平手的配對（只標註，不影響 rematched_local／residual_dark）
        'rematched_ambiguous': sum(1 for x in rematched if x['ambiguous']),
        'residual_dark': len(residual),
        'rematch_rate_of_coverage_pct': (
            round(len(rematched) / len(in_coverage) * 100, 1)
            if in_coverage else 0.0),
        'false_dark_removed_pct': (
            round((len(infra_recs) + len(rematched)) / dark_total * 100, 1)
            if dark_total else 0.0),
        'ais_vessels_indexed': len(tracks),
        'ais_coverage': {
            'start': (datetime.fromtimestamp(coverage_start, tz=timezone.utc)
                      .isoformat().replace('+00:00', 'Z')
                      if coverage_start else None),
            'end': (datetime.fromtimestamp(coverage_end, tz=timezone.utc)
                    .isoformat().replace('+00:00', 'Z')
                    if coverage_end else None),
        },
        'length_checked': len(length_checks),
        'length_mismatches': sum(1 for c in length_checks if c['mismatch']),
        # 有多少偵測日期用上了 CMR 的實際過境時刻（其餘用固定過境窗）
        's1_real_pass_dates': len({r['date'] for r in work_recs}
                                  & set(pass_table or {})),
    }

    infra_details = [
        {'lat': round(ci * INFRA_CELL_DEG, 3),
         'lon': round(cj * INFRA_CELL_DEG, 3),
         'dates_seen': len(dates)}
        for (ci, cj), dates in sorted(infra_cells.items(),
                                      key=lambda kv: -len(kv[1]))
    ]

    return {
        'params': {
            'base_error_km': BASE_ERROR_KM,
            'min_gate_km': MIN_GATE_KM,
            'max_gate_km': MAX_GATE_KM,
            'max_dt_hours': MAX_DT_HOURS,
            'max_match_cost': MAX_MATCH_COST,
            'ambiguity_margin': AMBIGUITY_MARGIN,
            # p1 = trajectory_model（擬合參數 + r90 收件）；p0 = 原本的固定係數推算
            'estimator': 'p1' if motion_params else 'p0',
            **({'admit_max_r90_km': motion_params.get('admit_max_r90_km'),
                'motion_params_generated_at': motion_params.get('generated_at')}
               if motion_params else {}),
            'infra_min_dates': INFRA_MIN_DATES,
            's1_pass_times_utc': [f"{h:02d}:{m:02d}" for _, h, m in
                                  fixed_passes],
        },
        'summary': summary,
        'rematched': rematched[:MAX_REMATCH_DETAILS],
        'infrastructure_cells': infra_details[:MAX_INFRA_DETAILS],
        'infrastructure': infrastructure,
        'residual_dark': residual[:MAX_RESIDUAL_DETAILS],
        'density_grid': density,
        'zone_series': zone_series,
        'length_checks': length_checks,
    }


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--source', choices=sorted(SOURCES), default='sar',
                    help='sar = Sentinel-1（預設）；optical = Sentinel-2 光學偵測')
    args = ap.parse_args(argv)
    cfg = SOURCES[args.source]

    print("=" * 70)
    print(f"🛰️  {cfg['label']} × 本地 AIS 重比對 — GFW 暗船去偽")
    print(f"執行時間: {datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} UTC")
    print("=" * 70)

    dark_records, source = load_dark_detections(cfg['detections'])
    if not dark_records:
        print("⚠️ 沒有可用的暗船偵測資料（先跑 fetch_gfw_data.py），跳過")
        return 0
    print(f"🔦 暗船偵測點: {len(dark_records)} 筆（來源: {source}）")

    tracks = load_ais_tracks()
    total_points = sum(len(tr['points']) for tr in tracks.values())
    print(f"🚢 本地 AIS: {len(tracks)} 艘、{total_points} 個軌跡點")
    if not tracks:
        print("⚠️ 沒有本地 AIS 軌跡，只做固定設施過濾")

    static_mask = load_fixed_infra_mask()
    if static_mask:
        print(f"🏗️ 靜態固定設施遮罩: {len(static_mask)} 點")

    pass_table = load_s1_pass_table() if cfg['use_pass_table'] else {}
    if not cfg['use_pass_table']:
        print("🛰️ 光學：使用 Sentinel-2 固定過境時刻 " +
              ", ".join(f"{h:02d}:{m:02d}" for _, h, m in cfg['fixed_passes']) + " UTC")
    elif pass_table:
        n = sum(len(v) for v in pass_table.values())
        print(f"🛰️ Sentinel-1 實際過境時刻: {len(pass_table)} 天、{n} 次過境（CMR）")
    else:
        print("ℹ️ 無 s1_pass_times.json — 使用固定過境窗（可跑 fetch_s1_passes.py 取得實際時刻）")

    # 跨執行偵測歷史：併入當下偵測 → 重現格才是可靠的固定設施訊號
    history = load_json(cfg['history'], {}, expect_type=dict)
    now_epoch = datetime.now(timezone.utc).timestamp()
    history = update_detection_history(history, dark_records, now_epoch)
    atomic_write_json(cfg['history'], history, compact=True)
    recurring_cells = recurring_cells_from_history(history)
    n_days = sum(len(v) for v in history.get('cells', {}).values())
    print(f"🗂️ 偵測歷史: {len(history.get('cells', {}))} 格、{n_days} 格·日"
          f"（保留 {HISTORY_RETENTION_DAYS} 天）→ 重現設施格 {len(recurring_cells)}")

    # P1 運動模型（data/trajectory_params.json，離線擬合後提交）；
    # 缺檔或 TRAJECTORY_ESTIMATOR=p0 時退回原本的固定係數推算
    motion_params = None
    if os.environ.get('TRAJECTORY_ESTIMATOR', 'p1') != 'p0':
        motion_params = trajectory_model.load_params()
    if motion_params:
        estimator_label = (f"p1（trajectory_params.json, r90 收件 ≤ "
                           f"{motion_params.get('admit_max_r90_km')}km）")
    else:
        estimator_label = 'p0（固定係數）'
    print(f"🧭 推算模型: {estimator_label}")

    result = run_matching(dark_records, tracks, static_mask,
                          pass_table=pass_table, recurring_cells=recurring_cells,
                          motion_params=motion_params,
                          fixed_passes=cfg['fixed_passes'])
    result['updated_at'] = datetime.now(timezone.utc).isoformat() \
        .replace('+00:00', 'Z')
    result['source'] = source
    result['sensor'] = args.source

    atomic_write_json(cfg['output'], result, compact=True)

    s = result['summary']
    print("\n" + "=" * 70)
    print(f"✅ 已儲存: {cfg['output']}")
    print(f"   暗偵測總數:      {s['dark_total']}")
    print(f"   固定設施過濾:    {s['infrastructure_filtered']} "
          f"（重現格 {s['infrastructure_cells_detected']}，來源 {s['infra_source']}）")
    print(f"   AIS 覆蓋內:      {s['in_ais_coverage']}")
    print(f"   本地重比對成功:  {s['rematched_local']} "
          f"({s['rematch_rate_of_coverage_pct']}% of coverage)")
    print(f"   殘餘暗船:        {s['residual_dark']}")
    print(f"   假暗船剔除率:    {s['false_dark_removed_pct']}%")
    if s['length_checked']:
        print(f"   船長交叉驗證:    {s['length_checked']} 筆 / "
              f"{s['length_mismatches']} 不符")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(main())
