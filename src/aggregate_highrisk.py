#!/usr/bin/env python3
"""
================================================================================
高風險船舶 週報/月報 彙整引擎
High-Risk Vessel Weekly / Monthly Aggregation
================================================================================

三個模式（`--mode`）：

* ``accumulate`` — 每次 update-data.yml 執行（2 次/日）：讀
  `data/highrisk_snapshot.json`（analyze_suspicious 寫出的完整 suspicious
  清單，gitignored），優先排序取前 `DAILY_MAX_ROWS` 艘（critical → 海纜
  滯留 → 離岸滯留 → 分數），對入選船做航程 enrichment（出港/進港港口、
  滯留海上時間 — 由 tier-1/2 航跡的港內↔海上轉換推得），合併進滾動累積檔
  `data/highrisk_accumulator.json`（committed，保留 45 天）。

* ``weekly`` — 週一至週三（UTC）若上一 ISO 週的輸出檔不存在則產生
  `docs/reports/weekly/<YYYY-Www>.json` + `.csv`：逐船彙整（船種/船籍/
  港口/海上時間/海纜滯留時數與均速）+ 0.1° 徘徊熱區格網 + 統計摘要。

* ``monthly`` — 每月 1-3 日（UTC）產生上一日曆月的
  `docs/reports/monthly/<YYYY-MM>.json` + `.csv`（同 schema，外加逐週
  mini 摘要與既有日報系列的月趨勢）— 直接從 accumulator 的日列彙整，
  不從週檔轉算（ISO 週會跨月界）。

設計備忘：
* 僅 stdlib + 專案模組（tests.yml 只裝 requests+pytest，不可 import pandas）。
* 日期一律 UTC；報表標示的區間是 UTC 日界。
* 事件列 [lat, lon, hours, avg_kn, start_date] 帶起始日 — 14 天航跡視窗下
  同一徘徊事件會連續多天出現在快照，彙整時以 (center, start_date) 去重、
  並只計「起始日落在報表區間內」的事件，否則熱區時數會被重複灌水。
* 出港/進港港口查 `geofence.PORTS`/`CN_PORTS`；CN 側只涵蓋閩/浙南/粵東，
  上海以北出發的船必然查無出港港口 — 以 `observed_span_only` 標明
  「觀測期間未見靠港」，不能與真實航程混為一談。
"""
import argparse
import csv
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from io_utils import atomic_write_json, load_json
from grid_utils import build_stat_grid

DATA_DIR = Path('data')
DOCS_DIR = Path('docs')
SNAPSHOT_FILE = DATA_DIR / 'highrisk_snapshot.json'
ACCUMULATOR_FILE = DATA_DIR / 'highrisk_accumulator.json'
MID_FLAGS_FILE = DATA_DIR / 'mid_flags.json'
DAILY_REPORTS_DIR = DOCS_DIR / 'reports'   # generate_report.py 的日報 JSON
WEEKLY_DIR = DAILY_REPORTS_DIR / 'weekly'
MONTHLY_DIR = DAILY_REPORTS_DIR / 'monthly'

RETENTION_DAYS = 45          # 涵蓋 31 天日曆月 + 產生期限的 grace
DAILY_MAX_ROWS = 400         # 每日進累積檔的船數上限（優先排序後截斷）
REPORT_MAX_VESSELS = 500     # 週/月報逐船明細上限（摘要仍涵蓋全部）
HOTSPOT_MAX_CELLS = 50
EVENT_CAP_PER_DAY = 5        # 與 analyze_suspicious.build_loiter_events 一致
CABLE_LOITER_MIN_HOURS = 3.0  # 與 analyze_suspicious.CABLE_LOITER_HOURS 一致
OFFSHORE_LOITER_MIN_DAYS = 5.0
GOV_TYPES = ('coastguard', 'msa', 'rescue', 'research')
RISK_ORDER = {'critical': 0, 'high': 1, 'medium': 2, 'normal': 3}
WEEKLY_GRACE_WEEKDAYS = (0, 1, 2)   # 週一~三（GitHub cron 延遲/漏跑是常態）
MONTHLY_GRACE_DAYS = 3              # 每月 1-3 日

AIS_HISTORY_FILE = DOCS_DIR / 'ais_history.json'   # 每 2 小時時段一筆的快照紀錄（90 天）
SLOT_HOURS = 2               # fetch_ais_data 的 period 時段長度（一天 12 格）
COVERAGE_GAP_WARN_H = 6      # 最長斷檔超過此時數 → 資料品質降級
COVERAGE_GAP_POOR_H = 24     # 斷一整天 → 品質差（徘徊/旁靠時數會被低估）
CABLE_ASSIGN_MAX_KM = 6.0    # 徘徊事件中心 → 最近海纜的指派上限（中心會偏離實際航跡）
CABLE_TOP_VESSELS = 5
RECURRENCE_WEEKS = 4         # 常客／新面孔回看週數（45 天保留足夠）
RECURRENCE_MIN_HISTORY_DAYS = 21   # 回看期累積不足 3 週 → 不下「新面孔」判定
PERSISTENT_MIN_WEEKS = 3

# 觸發訊號代碼 → (中文, English)；代碼定義見 analyze_suspicious.HIGHRISK_SIGNALS
SIGNAL_LABELS = {
    'cp': ('靠近海纜', 'Near cable'),
    'cl': ('海纜旁低速徘徊', 'Cable loitering'),
    'zz': ('之字航行', 'Zigzag'),
    'd2': ('200 米等深線活動', '200 m contour'),
    'ai': ('AIS 異常（改名／關機／身分變更）', 'AIS anomalies'),
    'nt': ('權宜或少見船籍', 'Rare / FoC flag'),
    'sx': ('制裁名單', 'Sanctions list'),
    'sc': ('制裁船身分掩蓋', 'Sanctioned identity concealment'),
    'sp': ('物理不可能（瞬移）', 'Impossible physics'),
    'sb': ('方框偽冒軌跡', 'Box spoofing'),
    'sr': ('圓形偽冒軌跡', 'Circle spoofing'),
    'ss': ('星芒偽冒軌跡', 'Starburst spoofing'),
    'im': ('ITU 登記不符', 'ITU MARS mismatch'),
    'st': ('旁靠 (STS)', 'Ship-to-ship transfer'),
    'ol': ('外海長期徘徊', 'Offshore loitering'),
    'sv': ('割草式測線', 'Survey pattern'),
    'gf': ('公務船編隊', 'Gov formation'),
    'gc': ('伴航公務船', 'Gov companion'),
    'ia': ('同名分身', 'Identity alias'),
}

# 方法／資料節奏變更紀錄 —— 跨越這些日期的期別數字不能直接比較。
# 新增規則變更時在這裡加一筆（日期 = 生效的 UTC 日）。
METHOD_CHANGES = [
    {'date': '2026-12-11',
     'zh': '本機管線改為每小時快照：海纜徘徊與旁靠（STS 門檻 1 小時，兩個快照即成立）更容易被觀測到，與更早的期別不能直接比較。',
     'en': 'Local pipeline moved to hourly snapshots: cable loitering and ship-to-ship transfers (1 h threshold, now met by two snapshots) are observed more often, so counts are not comparable with earlier periods.'},
    {'date': '2026-12-21',
     'zh': '評分規則修正：「物理不可能／方框」偽冒改為次數＋比例並要求航行中，身分變更與旁靠排除漁網信標 —— critical 船數因此大幅下降，不代表威脅減少。',
     'en': 'Scoring fix: impossible-physics and box spoofing now need both a count and a rate on vessels under way, and identity changes / STS exclude net beacons. Critical counts drop sharply because of this, not because threats fell.'},
]

CSV_COLUMNS = [
    'mmsi', 'name', 'vessel_type', 'gov_category',
    'flag_mid', 'flag_en', 'flag_zh',
    'max_risk_score', 'risk_level', 'days_seen',
    'cable_loiter_hours', 'cable_loiter_avg_speed_kn', 'cable_loiter_events',
    'cables_nearby', 'offshore_loiter_days',
    'non_top10_flag', 'sanctioned',
    'departure_port', 'departure_time_utc',
    'arrival_port', 'arrival_time_utc',
    'time_at_sea_hours', 'time_at_sea_note',
    'last_lat', 'last_lon', 'last_zone', 'last_seen_utc',
    'prior_weeks_flagged', 'sts_count', 'signals',
    'sanction_registered_name', 'sanction_imo', 'sanction_programs',
    'sanction_identity_concealment',
]


# ══════════════════════════════════════════════════════════════════
# 船籍（MMSI MID → 國名）
# ══════════════════════════════════════════════════════════════════

def load_mid_flags(path=MID_FLAGS_FILE):
    """載入 MID→國名表（data/mid_flags.json，與 docs/js/map-data.js 的
    MID_FLAG_TABLE 由 tests/test_mid_flags.py 保持同步）。"""
    return load_json(path, {}, expect_type=dict)


def flag_for_mmsi(mmsi, table):
    """MMSI 前 3 碼 (MID) → {'mid', 'en', 'zh'}；查無/過短給 Unknown。"""
    mid = str(mmsi or '')[:3]
    if len(mid) < 3:
        return {'mid': mid, 'en': 'Unknown', 'zh': '未知'}
    entry = table.get(mid)
    if not entry:
        return {'mid': mid, 'en': 'Unknown', 'zh': '未知'}
    return {'mid': mid, 'en': entry.get('en', 'Unknown'),
            'zh': entry.get('zh', '未知')}


# ══════════════════════════════════════════════════════════════════
# 每日選船（優先排序 + 截斷）
# ══════════════════════════════════════════════════════════════════

def select_daily_highrisk(rows, max_rows=DAILY_MAX_ROWS):
    """優先排序取前 max_rows 艘（純函式）。

    排序：critical 優先 → 海纜滯留 → 離岸滯留 → 分數降冪 → MMSI（穩定）。
    高風險船 ~1750 艘且大多是海纜旁低速作業的漁船，全收會讓累積檔失控
    （本 repo 已被大檔撐爆過）；統計摘要另計全量，只有逐船明細被截斷。
    """
    def key(r):
        return (
            0 if r.get('risk_level') == 'critical' else 1,
            0 if r.get('cable_loitering') else 1,
            0 if r.get('offshore_loitering') else 1,
            -(r.get('risk_score') or 0),
            str(r.get('mmsi') or ''),
        )
    return sorted(rows, key=key)[:max_rows]


# ══════════════════════════════════════════════════════════════════
# 航程切分（出港/進港/海上時間）
# ══════════════════════════════════════════════════════════════════

def _parse_ts(ts):
    try:
        return datetime.fromisoformat(str(ts).replace('Z', '+00:00'))
    except (ValueError, TypeError):
        return None


def empty_voyage():
    return {'as_of': None, 'departure_port': None, 'departure_time': None,
            'arrival_port': None, 'arrival_time': None,
            'at_sea_hours': None, 'observed_span_only': True}


def segment_voyages(points, port_lookup):
    """從航跡點推出港/進港與海上時間（純函式，port_lookup 可注入）。

    points: [{'t', 'lat', 'lon', ...}]（未必排序）。port_lookup(lat, lon)
    → 港名或 None（生產環境用 geofence.is_in_port_cached）。

    邏輯：逐點標記在港/海上 → 壓成交替的 run → 取最近一段：
    * 最後在海上：出港 = 前一個港 run 的港名/離港時間；海上時間 = 尾段
      海上 run 的跨度；進港 = None。
    * 最後在港內：進港 = 尾段港 run 的港名/抵達時間；海上時間 = 其前一段
      海上 run 跨度；出港 = 再前一個港 run。
    * 全程無港：observed_span_only=True，海上時間 = 整段觀測跨度 —
      「未觀測到靠港」≠「沒有靠港」（CN_PORTS 只涵蓋閩/浙南/粵東）。

    注意：AIS 快照 2h 一筆，短暫進出港可能被跳過；港以點+半徑近似。
    """
    seq = []
    for p in points or []:
        t = _parse_ts(p.get('t'))
        if t is None or p.get('lat') is None or p.get('lon') is None:
            continue
        seq.append((t, p['lat'], p['lon']))
    if not seq:
        return empty_voyage()
    seq.sort(key=lambda x: x[0])

    # 壓成交替 run：{'port': 港名或 None, 'start': t, 'end': t}
    runs = []
    for t, lat, lon in seq:
        port = port_lookup(lat, lon)
        state = bool(port)
        if runs and bool(runs[-1]['port']) == state:
            runs[-1]['end'] = t
            if port:
                runs[-1]['port'] = port
        else:
            runs.append({'port': port if port else None, 'start': t, 'end': t})

    as_of = seq[-1][0].isoformat()

    def hours(run):
        return round((run['end'] - run['start']).total_seconds() / 3600, 1)

    if not any(r['port'] for r in runs):
        return {'as_of': as_of, 'departure_port': None, 'departure_time': None,
                'arrival_port': None, 'arrival_time': None,
                'at_sea_hours': round(
                    (seq[-1][0] - seq[0][0]).total_seconds() / 3600, 1),
                'observed_span_only': True}

    last = runs[-1]
    if last['port']:
        # 目前在港內 → 已完成一段航程（或全程在港）
        sea = runs[-2] if len(runs) >= 2 else None
        dep = runs[-3] if len(runs) >= 3 else None
        return {'as_of': as_of,
                'departure_port': dep['port'] if dep else None,
                'departure_time': dep['end'].isoformat() if dep else None,
                'arrival_port': last['port'],
                'arrival_time': last['start'].isoformat(),
                'at_sea_hours': hours(sea) if sea else 0.0,
                'observed_span_only': False}

    # 目前在海上
    dep = runs[-2] if len(runs) >= 2 else None
    return {'as_of': as_of,
            'departure_port': dep['port'] if dep else None,
            'departure_time': dep['end'].isoformat() if dep else None,
            'arrival_port': None, 'arrival_time': None,
            'at_sea_hours': hours(last),
            'observed_span_only': dep is None}


# ══════════════════════════════════════════════════════════════════
# 累積檔（rolling accumulator）
# ══════════════════════════════════════════════════════════════════

def new_accumulator():
    return {'version': 1, 'updated_at': None,
            'retention_days': RETENTION_DAYS, 'vessels': {}, 'daily': {}}


def _ev_key(e):
    """事件跨日去重鍵：中心座標（2dp ≈ 1km）+ 起始日。同一事件在後續
    執行中可能還在增長（時數變大、中心微移），粗化座標吸收這種漂移。"""
    start = e[4] if len(e) > 4 else None
    return (round(e[0], 2), round(e[1], 2), start)


def _merge_events(old, new, cap=EVENT_CAP_PER_DAY):
    """以 _ev_key 去重合併事件列，同鍵取時數較大者，依時數降冪 cap。"""
    merged = {}
    for e in list(old or []) + list(new or []):
        k = _ev_key(e)
        if k not in merged or (e[2] or 0) > (merged[k][2] or 0):
            merged[k] = list(e)
    out = sorted(merged.values(), key=lambda e: -(e[2] or 0))
    return out[:cap]


def merge_into_accumulator(acc, date_key, rows, metas,
                           retention_days=RETENTION_DAYS, now_iso=None):
    """把一日的高風險列與船隻 meta 合併進累積檔（純函式，就地修改後回傳）。

    per-(date, mmsi) 取 max（分數/滯留時數/離岸天數）、事件去重 union、
    meta latest-wins；daily 只留最近 retention_days 天；沒有任何日列的
    船隻 meta 一併剪除。輸出鍵排序（git delta 才穩定）。
    """
    daily = acc.setdefault('daily', {})
    vessels = acc.setdefault('vessels', {})
    day = daily.setdefault(date_key, {})

    for row in rows:
        mmsi = str(row.get('mmsi') or '')
        if not mmsi:
            continue
        new = {
            's': row.get('risk_score') or 0,
            'lv': row.get('risk_level') or 'normal',
            'lh': row.get('loiter_h') or 0,
            'lk': row.get('loiter_kn'),
            'od': row.get('off_days') or 0,
            'cb': sorted(set(row.get('cables') or [])),
            'ev': [list(e) for e in (row.get('ev') or [])],
            'nt': 1 if row.get('non_top10_flag') else 0,
            'sx': 1 if row.get('sanctioned') else 0,
            'sg': sorted(set(row.get('sig') or [])),
            'st': row.get('sts') or 0,
        }
        # 舊快照沒有 sig/sts：不寫空鍵，彙整端才分得出「沒觸發」與「沒記錄」
        if row.get('sig') is None:
            del new['sg']
        if not new['st']:
            del new['st']
        rec = day.get(mmsi)
        if rec is None:
            day[mmsi] = new
            continue
        if new['s'] >= rec.get('s', 0):
            rec['s'] = new['s']
            rec['lv'] = new['lv']
        if new['lh'] >= rec.get('lh', 0):
            rec['lh'] = new['lh']
            rec['lk'] = new['lk']
        rec['od'] = max(rec.get('od', 0), new['od'])
        rec['cb'] = sorted(set(rec.get('cb', [])) | set(new['cb']))[:5]
        rec['ev'] = _merge_events(rec.get('ev'), new['ev'])
        rec['nt'] = max(rec.get('nt', 0), new['nt'])
        rec['sx'] = max(rec.get('sx', 0), new['sx'])
        if 'sg' in new or 'sg' in rec:
            rec['sg'] = sorted(set(rec.get('sg', [])) | set(new.get('sg', [])))
        st = max(rec.get('st', 0), new.get('st', 0))
        if st:
            rec['st'] = st

    for mmsi, meta in (metas or {}).items():
        vessels[str(mmsi)] = meta

    keep = sorted(daily)[-retention_days:]
    live = set()
    for d in keep:
        live.update(daily[d].keys())
    acc['daily'] = {d: {m: daily[d][m] for m in sorted(daily[d])}
                    for d in keep}
    acc['vessels'] = {m: vessels[m] for m in sorted(vessels) if m in live}
    acc['version'] = 1
    acc['retention_days'] = retention_days
    acc['updated_at'] = now_iso or datetime.now(timezone.utc).isoformat()
    return acc


# ══════════════════════════════════════════════════════════════════
# 區間彙整（週/月共用）
# ══════════════════════════════════════════════════════════════════

def bucket_range(acc, start_key, end_key):
    """彙整 [start_key, end_key]（含）的日列 → 逐船 aggregate（純函式）。

    事件只計「起始日落在區間內」的（14 天航跡視窗會把更早的事件帶進
    當日快照，不濾會重複灌水）；無起始日的舊格式事件保留。
    回傳 (per_mmsi dict, daily_counts, days_present)。
    """
    daily = acc.get('daily', {})
    days = [d for d in sorted(daily) if start_key <= d <= end_key]
    vessels = {}
    daily_counts = {}
    for d in days:
        daily_counts[d] = len(daily[d])
        for mmsi, rec in daily[d].items():
            v = vessels.setdefault(mmsi, {
                'days_seen': 0, 'max_score': 0, 'risk_level': 'normal',
                'loiter_hours': 0.0, 'loiter_kn_fallback': None,
                'cables': set(), 'off_days': 0.0, 'events': {},
                'non_top10': False, 'sanctioned': False,
                'signals': set(), 'signal_days': 0, 'sts': 0})
            v['days_seen'] += 1
            s = rec.get('s', 0)
            if (s > v['max_score']
                    or (s == v['max_score']
                        and RISK_ORDER.get(rec.get('lv'), 3)
                        < RISK_ORDER.get(v['risk_level'], 3))):
                v['max_score'] = s
                v['risk_level'] = rec.get('lv', 'normal')
            if (rec.get('lh') or 0) >= v['loiter_hours']:
                v['loiter_hours'] = rec.get('lh') or 0
                v['loiter_kn_fallback'] = rec.get('lk')
            v['off_days'] = max(v['off_days'], rec.get('od') or 0)
            v['cables'].update(rec.get('cb') or [])
            for e in rec.get('ev') or []:
                start = e[4] if len(e) > 4 else None
                if start and not (start_key <= start <= end_key):
                    continue
                k = _ev_key(e)
                if k not in v['events'] or (e[2] or 0) > (v['events'][k][2] or 0):
                    v['events'][k] = e
            v['non_top10'] = v['non_top10'] or bool(rec.get('nt'))
            v['sanctioned'] = v['sanctioned'] or bool(rec.get('sx'))
            if 'sg' in rec:
                v['signals'].update(rec['sg'])
                v['signal_days'] += 1
            v['sts'] = max(v['sts'], rec.get('st') or 0)
    return vessels, daily_counts, days


# ══════════════════════════════════════════════════════════════════
# 週報加值區塊：資料涵蓋／方法變更／各海纜曝險／常客與新面孔／制裁船
# ══════════════════════════════════════════════════════════════════

def _day(key):
    return datetime.strptime(key, '%Y-%m-%d').date()


def _quantile(xs, q):
    xs = sorted(xs)
    if not xs:
        return None
    i = (len(xs) - 1) * q
    lo = int(i)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (i - lo)


def load_snapshot_times(path=AIS_HISTORY_FILE):
    """docs/ais_history.json → 快照時刻 list[datetime]（UTC，已排序）。

    該檔每 2 小時時段只留最新一筆（period_key 去重），保留 90 天、提交進
    repo —— 是唯一能回答「那一週到底抓到幾次 AIS」的紀錄（累積檔只記船，
    快照斷掉時船數照樣會掉，看不出是船少了還是資料少了）。
    """
    out = []
    for e in load_json(path, [], expect_type=list) or []:
        t = _parse_ts(e.get('timestamp')) if isinstance(e, dict) else None
        if t:
            out.append(t)
    return sorted(set(out))


def coverage_stats(times, start_key, end_key, now=None):
    """區間內 AIS 快照涵蓋度（純函式）。

    以 2 小時時段計：期望 12 格/天，實際有快照的格數 = 涵蓋率。最長斷檔含
    區間兩端（區間從 00:00 開始卻到中午才有第一個快照，那半天就是斷檔）；
    紀錄本身晚於區間起點開始時（`partial`），起點改從第一筆紀錄算。
    回傳 dict；區間內完全沒有紀錄 → {'known': False}。
    """
    t0 = datetime.combine(_day(start_key), datetime.min.time(), timezone.utc)
    t1 = datetime.combine(_day(end_key) + timedelta(days=1),
                          datetime.min.time(), timezone.utc)
    if now is not None and now < t1:
        t1 = now
    pts = [t for t in times if t0 <= t < t1]
    if not pts:
        return {'known': False}
    partial = bool(times) and times[0] > t0
    begin = max(t0, times[0]) if partial else t0
    slots = {(t - begin).total_seconds() // (SLOT_HOURS * 3600) for t in pts}
    expected = max(1, int(-(-(t1 - begin).total_seconds()
                            // (SLOT_HOURS * 3600))))
    seq = [begin] + pts + [t1]
    gaps = [((b - a).total_seconds() / 3600, a, b)
            for a, b in zip(seq, seq[1:])]
    inner = [(b - a).total_seconds() / 3600 for a, b in zip(pts, pts[1:])]
    worst = max(gaps, key=lambda g: g[0])
    per_day = Counter(t.date().isoformat() for t in pts)
    n_days = (_day(end_key) - _day(start_key)).days + 1
    all_days = [(_day(start_key) + timedelta(days=i)).isoformat()
                for i in range(n_days)]
    if partial:
        all_days = [d for d in all_days if d >= begin.date().isoformat()]
    max_gap = round(worst[0], 1)
    fill = round(min(len(slots), expected) / expected, 3)
    if max_gap >= COVERAGE_GAP_POOR_H or fill < 0.5:
        quality = 'poor'
    elif max_gap > COVERAGE_GAP_WARN_H or fill < 0.8:
        quality = 'degraded'
    else:
        quality = 'good'
    return {
        'known': True,
        'partial': partial,
        'since': begin.isoformat() if partial else None,
        'snapshots': len(pts),
        'slots_filled': min(len(slots), expected),
        'slots_expected': expected,
        'slot_hours': SLOT_HOURS,
        'fill_rate': fill,
        'median_interval_h': (round(_quantile(inner, 0.5), 2)
                              if inner else None),
        'p90_interval_h': round(_quantile(inner, 0.9), 2) if inner else None,
        'max_gap_h': max_gap,
        'max_gap_from': worst[1].isoformat(),
        'max_gap_to': worst[2].isoformat(),
        'days_with_data': sum(1 for d in all_days if per_day.get(d)),
        'days_total': len(all_days),
        'per_day': {d: per_day.get(d, 0) for d in all_days},
        'quality': quality,
    }


def method_notes(start_key, end_key, prev_start_key=None,
                 changes=METHOD_CHANGES):
    """與本期相關的方法變更。

    scope：`in_period`（區間內，本期數字新舊規則混算）、`since_previous`
    （上一期起點到本期起點之間，與上期不可直接比）、`after_period`（區間
    結束後才修正 —— 只在回補重產舊期別時出現，提醒本期用的是舊規則）。
    """
    out = []
    for c in changes:
        d = c['date']
        if start_key <= d <= end_key:
            scope = 'in_period'
        elif prev_start_key and prev_start_key <= d < start_key:
            scope = 'since_previous'
        elif d > end_key:
            scope = 'after_period'
        else:
            continue
        out.append({'date': d, 'scope': scope, 'zh': c['zh'], 'en': c['en']})
    return out


def load_cable_index():
    """海纜線段（含 slug）+ 顯示名查表；缺檔/失敗 → ([], fallback)。"""
    try:
        from analyze_suspicious import load_cable_segments, cable_display_name
        return load_cable_segments(), cable_display_name
    except Exception as e:  # pragma: no cover - 缺檔時週報其他部分照常
        print(f'⚠️ 海纜線段載入失敗，略過各海纜曝險: {e}')
        return [], (lambda slug: slug)


def nearest_cable_slug(lat, lon, segments, max_km=CABLE_ASSIGN_MAX_KM):
    """事件中心 → (最近海纜 slug, 距離 km)；max_km 內沒有 → (None, None)。"""
    from analyze_suspicious import point_to_segment_distance_km
    pad = max_km / 100.0 + 0.01
    best = (None, None)
    for seg in segments:
        la0, lo0, la1, lo1 = seg['bbox']
        if lat < la0 - pad or lat > la1 + pad or lon < lo0 - pad or lon > lo1 + pad:
            continue
        pts = seg['points']
        for i in range(len(pts) - 1):
            d = point_to_segment_distance_km(lat, lon, pts[i][0], pts[i][1],
                                             pts[i + 1][0], pts[i + 1][1])
            if d <= max_km and (best[1] is None or d < best[1]):
                best = (seg.get('slug'), d)
    return best


def _type_bucket(vt):
    if vt in ('cargo', 'tanker', 'lng'):
        return 'commercial'
    if vt == 'fishing':
        return 'fishing'
    if vt in GOV_TYPES:
        return 'gov'
    return 'other'


def cable_exposure(vessels, meta_all, mid_table, segments,
                   name_of=lambda s: s, max_km=CABLE_ASSIGN_MAX_KM,
                   top_n=CABLE_TOP_VESSELS):
    """各海纜曝險表（純函式；segments 可注入合成資料）。

    每個區間內去重後的徘徊事件，以中心點指派給 max_km 內最近的海纜。
    回傳 (list 依滯留時數降冪, 未能指派的事件數)。熱區格看的是「哪片海」，
    這張表回答的是「哪條纜」—— 斷纜時要問的是後者。
    """
    cables = {}
    unassigned = 0
    for mmsi, v in vessels.items():
        meta = meta_all.get(mmsi, {})
        vt = meta.get('type') or 'unknown'
        for e in v['events'].values():
            slug, dist = nearest_cable_slug(e[0], e[1], segments, max_km)
            if not slug:
                unassigned += 1
                continue
            c = cables.setdefault(slug, {
                'slug': slug, 'name': name_of(slug), 'loiter_hours': 0.0,
                'events': 0, 'max_event_hours': 0.0, '_sp_w': 0.0,
                '_sp_h': 0.0, '_vessels': {}, '_dist': []})
            h = e[2] or 0
            c['loiter_hours'] += h
            c['events'] += 1
            c['max_event_hours'] = max(c['max_event_hours'], h)
            c['_dist'].append(dist)
            if isinstance(e[3], (int, float)) and h > 0:
                c['_sp_w'] += e[3] * h
                c['_sp_h'] += h
            pv = c['_vessels'].setdefault(mmsi, {
                'mmsi': mmsi, 'name': meta.get('name') or '',
                'vessel_type': vt, 'hours': 0.0, 'events': 0,
                'sanctioned': v.get('sanctioned', False),
                'risk_level': v.get('risk_level')})
            pv['hours'] += h
            pv['events'] += 1
    out = []
    for c in cables.values():
        vs = sorted(c['_vessels'].values(),
                    key=lambda x: (-x['hours'], x['mmsi']))
        for x in vs:
            x['hours'] = round(x['hours'], 1)
            f = flag_for_mmsi(x['mmsi'], mid_table)
            x['flag_zh'], x['flag_en'] = f['zh'], f['en']
        by_type = Counter(_type_bucket(x['vessel_type']) for x in vs)
        out.append({
            'slug': c['slug'], 'name': c['name'],
            'loiter_hours': round(c['loiter_hours'], 1),
            'events': c['events'],
            'vessels': len(vs),
            'max_event_hours': round(c['max_event_hours'], 1),
            'avg_speed_kn': (round(c['_sp_w'] / c['_sp_h'], 1)
                             if c['_sp_h'] else None),
            'median_distance_km': round(_quantile(c['_dist'], 0.5), 2),
            'by_type': dict(by_type),
            'sanctioned_vessels': sum(1 for x in vs if x['sanctioned']),
            'top_vessels': vs[:top_n],
        })
    out.sort(key=lambda c: (-c['loiter_hours'], c['slug']))
    return out, unassigned


def prior_week_presence(acc, start_key, weeks=RECURRENCE_WEEKS):
    """區間起點前 weeks 個 7 天窗，每艘船出現在幾個窗（純函式）。

    回傳 (counts {mmsi: n}, history_days = 回看期內實際有累積的天數)。
    """
    daily = acc.get('daily', {})
    start = _day(start_key)
    counts = Counter()
    history_days = 0
    for w in range(weeks):
        hi = start - timedelta(days=7 * w + 1)
        lo = hi - timedelta(days=6)
        seen = set()
        for d in daily:
            if lo.isoformat() <= d <= hi.isoformat():
                history_days += 1
                seen.update(daily[d].keys())
        counts.update(seen)
    return dict(counts), history_days


def recurrence_summary(rows, history_days, weeks=RECURRENCE_WEEKS):
    """常客／新面孔摘要（rows 已帶 prior_weeks_flagged）。"""
    enough = history_days >= RECURRENCE_MIN_HISTORY_DAYS
    persistent = [r for r in rows
                  if r['prior_weeks_flagged'] >= PERSISTENT_MIN_WEEKS]
    new = [r for r in rows if r['prior_weeks_flagged'] == 0]
    def brief(r):
        return {k: r.get(k) for k in (
            'mmsi', 'name', 'vessel_type', 'flag_zh', 'flag_en',
            'max_risk_score', 'risk_level', 'days_seen',
            'prior_weeks_flagged', 'cable_loiter_hours', 'sanctioned')}
    persistent.sort(key=lambda r: (-r['prior_weeks_flagged'],
                                   -r['days_seen'], -r['max_risk_score'],
                                   r['mmsi']))
    new_top = sorted(new, key=lambda r: (-r['max_risk_score'],
                                         -r['cable_loiter_hours'], r['mmsi']))
    return {
        'lookback_weeks': weeks,
        'history_days': history_days,
        'history_sufficient': enough,
        'persistent_min_weeks': PERSISTENT_MIN_WEEKS,
        'persistent_vessels': len(persistent),
        'new_vessels': len(new) if enough else None,
        'returning_vessels': len(rows) - len(new) if enough else None,
        'persistent': [brief(r) for r in persistent[:15]],
        'new_top': [brief(r) for r in new_top[:10]] if enough else [],
    }


def load_sanction_fallback(path=DATA_DIR / 'suspicious_vessels.json'):
    """目前評分輸出的制裁命中 → {mmsi: compact sanction info}。

    累積檔的船隻 meta 在 2026-12-22 之前沒有記制裁登記資料；制裁名單是
    以 IMO 比對的靜態清單，同一 MMSI 的登記資料不會隨週次改變，所以舊期別
    用現在的評分結果補上。查不到（船已離開 14 天視窗）就留空。
    """
    d = load_json(path, None, expect_type=dict) or {}
    try:
        from analyze_suspicious import compact_sanction_info
    except Exception:  # pragma: no cover
        return {}
    out = {}
    for c in (d.get('all_classifications') or []) + \
            (d.get('suspicious_vessels') or []):
        info = compact_sanction_info(c) if isinstance(c, dict) else None
        if info and c.get('mmsi'):
            out[str(c['mmsi'])] = info
    return out


def sanctioned_roster(rows, meta_all, fallback=None):
    """制裁船名冊（rows = build_period_report 的逐船列）。"""
    out = []
    fallback = fallback or {}
    for r in rows:
        if not r.get('sanctioned'):
            continue
        sx = ((meta_all.get(r['mmsi'], {}) or {}).get('sanction')
              or fallback.get(r['mmsi']) or {})
        out.append({
            'mmsi': r['mmsi'],
            'ais_name': r.get('name') or '',
            'registered_name': sx.get('name'),
            'imo': sx.get('imo'),
            'programs': sx.get('programs') or [],
            'vessel_class': sx.get('class'),
            'identity_concealment': bool(sx.get('conceal')),
            'vessel_type': r.get('vessel_type'),
            'flag_zh': r.get('flag_zh'), 'flag_en': r.get('flag_en'),
            'max_risk_score': r.get('max_risk_score'),
            'days_seen': r.get('days_seen'),
            'cable_loiter_hours': r.get('cable_loiter_hours'),
            'offshore_loiter_days': r.get('offshore_loiter_days'),
            'sts_count': r.get('sts_count'),
            'last_lat': r.get('last_lat'), 'last_lon': r.get('last_lon'),
            'last_zone': r.get('last_zone'),
            'last_seen_utc': r.get('last_seen_utc'),
        })
    out.sort(key=lambda x: (-(x['max_risk_score'] or 0), x['mmsi']))
    return out


def signal_breakdown(vessels):
    """觸發指標 → 船數（只算有 sg 紀錄的船；舊日列不計入分母）。"""
    known = [v for v in vessels.values() if v.get('signal_days')]
    c = Counter()
    for v in known:
        c.update(v['signals'])
    order = list(SIGNAL_LABELS)
    return {
        'vessels_with_signals': len(known),
        'counts': {k: c[k] for k in order if c.get(k)},
        # 前端直接用這份標籤，不另外維護一份代碼表
        'labels': {k: list(SIGNAL_LABELS[k]) for k in order if c.get(k)},
    }


def build_period_report(acc, start_key, end_key, mid_table, period_fields,
                        max_vessels=REPORT_MAX_VESSELS,
                        max_cells=HOTSPOT_MAX_CELLS,
                        snapshot_times=None, cable_segments=None,
                        cable_name=lambda s: s, prev_start_key=None,
                        now=None, sanction_fallback=None):
    """組出週/月報的完整 JSON 結構（純函式）。

    snapshot_times（`load_snapshot_times()`）→ `coverage`；cable_segments
    （`load_cable_index()`）→ `cable_exposure`；兩者為 None 時該區塊省略，
    舊測試與冷啟動不受影響。
    """
    vessels, daily_counts, days = bucket_range(acc, start_key, end_key)
    meta_all = acc.get('vessels', {})
    prior, history_days = prior_week_presence(acc, start_key)

    rows = []
    hotspot_events = []
    loiter_hours_total = 0.0
    for mmsi, v in vessels.items():
        meta = meta_all.get(mmsi, {})
        flag = flag_for_mmsi(mmsi, mid_table)
        evs = sorted(v['events'].values(), key=lambda e: -(e[2] or 0))
        # 事件時數加權均速；區間內無事件時退回滯留時數最大那天的均速
        sp_h = sum(e[2] for e in evs
                   if isinstance(e[3], (int, float)) and (e[2] or 0) > 0)
        sp_w = sum(e[3] * e[2] for e in evs
                   if isinstance(e[3], (int, float)) and (e[2] or 0) > 0)
        avg_kn = round(sp_w / sp_h, 1) if sp_h else v['loiter_kn_fallback']
        ev_hours = sum((e[2] or 0) for e in evs)
        loiter_hours_total += ev_hours
        for e in evs:
            hotspot_events.append({
                'lat': e[0], 'lon': e[1], 'mmsi': mmsi,
                'hours': e[2], 'avg_speed_kn': e[3]})
        voyage = meta.get('voyage') or {}
        vt = meta.get('type') or 'unknown'
        rows.append({
            'mmsi': mmsi,
            'name': meta.get('name') or '',
            'vessel_type': vt,
            'gov_category': vt if vt in GOV_TYPES else '',
            'flag_mid': flag['mid'],
            'flag_en': flag['en'],
            'flag_zh': flag['zh'],
            'max_risk_score': v['max_score'],
            'risk_level': v['risk_level'],
            'days_seen': v['days_seen'],
            'cable_loiter_hours': round(v['loiter_hours'], 1),
            'cable_loiter_avg_speed_kn': avg_kn,
            'cable_loiter_events': len(evs),
            'cables_nearby': sorted(v['cables']),
            'offshore_loiter_days': round(v['off_days'], 1),
            'non_top10_flag': v['non_top10'],
            'sanctioned': v['sanctioned'],
            'departure_port': voyage.get('departure_port'),
            'departure_time_utc': voyage.get('departure_time'),
            'arrival_port': voyage.get('arrival_port'),
            'arrival_time_utc': voyage.get('arrival_time'),
            'time_at_sea_hours': voyage.get('at_sea_hours'),
            'time_at_sea_note': ('未觀測到靠港'
                                 if voyage.get('observed_span_only') else ''),
            'last_lat': meta.get('last_lat'),
            'last_lon': meta.get('last_lon'),
            'last_zone': meta.get('zone'),
            'last_seen_utc': meta.get('last_seen'),
            'prior_weeks_flagged': prior.get(mmsi, 0),
            'sts_count': v.get('sts', 0),
            'signals': [k for k in SIGNAL_LABELS if k in v.get('signals', ())],
        })
        # 制裁欄位只寫在制裁船上（逐船明細 500 列，空欄位會讓檔案多 ~1/3；
        # CSV 缺鍵自動留空）
        sx = (meta.get('sanction')
              or (sanction_fallback or {}).get(mmsi) or {})
        if v['sanctioned'] and sx:
            rows[-1].update({
                'sanction_registered_name': sx.get('name'),
                'sanction_imo': sx.get('imo'),
                'sanction_programs': sx.get('programs') or [],
                'sanction_identity_concealment': bool(sx.get('conceal')),
            })

    rows.sort(key=lambda r: (-r['max_risk_score'],
                             RISK_ORDER.get(r['risk_level'], 3), r['mmsi']))

    by_type = Counter(r['vessel_type'] for r in rows)
    by_flag = {}
    for r in rows:
        f = by_flag.setdefault(r['flag_mid'], {
            'en': r['flag_en'], 'zh': r['flag_zh'], 'count': 0})
        f['count'] += 1
    by_flag = dict(sorted(by_flag.items(), key=lambda kv: -kv[1]['count']))

    summary = {
        'unique_highrisk': len(rows),
        'critical': sum(1 for r in rows if r['risk_level'] == 'critical'),
        'high': sum(1 for r in rows if r['risk_level'] == 'high'),
        'cable_loiter_vessels': sum(
            1 for r in rows
            if r['cable_loiter_events'] > 0
            or r['cable_loiter_hours'] >= CABLE_LOITER_MIN_HOURS),
        'cable_loiter_hours_total': round(loiter_hours_total, 1),
        'offshore_loiter_vessels': sum(
            1 for r in rows
            if r['offshore_loiter_days'] >= OFFSHORE_LOITER_MIN_DAYS),
        'non_top10_flag_vessels': sum(1 for r in rows if r['non_top10_flag']),
        'sanctioned_vessels': sum(1 for r in rows if r['sanctioned']),
        'sts_vessels': sum(1 for r in rows if r['sts_count']),
        'by_type': dict(by_type.most_common()),
        'by_flag': by_flag,
        'daily_counts': daily_counts,
    }
    sanctioned = sanctioned_roster(rows, meta_all, sanction_fallback)
    summary['sanction_identity_concealment'] = sum(
        1 for x in sanctioned if x['identity_concealment'])
    recurrence = recurrence_summary(rows, history_days)
    summary['persistent_vessels'] = recurrence['persistent_vessels']
    summary['new_vessels'] = recurrence['new_vessels']

    report = dict(period_fields)
    report.update({
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'start': start_key,
        'end': end_key,
        'days_covered': len(days),
        'daily_cap': DAILY_MAX_ROWS,
        'vessel_detail_cap': max_vessels,
        'summary': summary,
        'hotspots': build_stat_grid(hotspot_events)[:max_cells],
        'method_notes': method_notes(start_key, end_key, prev_start_key),
        'recurrence': recurrence,
        'sanctioned': sanctioned,
        'signals': signal_breakdown(vessels),
        'vessels': rows[:max_vessels],
    })
    if snapshot_times is not None:
        report['coverage'] = coverage_stats(snapshot_times, start_key,
                                            end_key, now=now)
    if cable_segments is not None:
        exposure, unassigned = cable_exposure(
            vessels, meta_all, mid_table, cable_segments, cable_name)
        report['cable_exposure'] = exposure
        report['cable_exposure_unassigned_events'] = unassigned
    return report


# ══════════════════════════════════════════════════════════════════
# 期間計算 / gate
# ══════════════════════════════════════════════════════════════════

def previous_iso_week(today):
    """回傳 (label '2026-W35', 週一 date, 週日 date) — 上一個完整 ISO 週。"""
    monday_this = today - timedelta(days=today.weekday())
    start = monday_this - timedelta(days=7)
    end = start + timedelta(days=6)
    iso = start.isocalendar()
    return f'{iso[0]}-W{iso[1]:02d}', start, end


def previous_month(today):
    """回傳 (label '2026-08', 月首 date, 月末 date) — 上一個日曆月。"""
    first_this = today.replace(day=1)
    end = first_this - timedelta(days=1)
    start = end.replace(day=1)
    return start.strftime('%Y-%m'), start, end


def should_run_weekly(today, out_path, force=False):
    """週一~三且輸出檔不存在才跑（GitHub cron 延遲/漏跑需要 grace window，
    輸出檔存在 gate 讓補跑/重跑冪等）。"""
    if force:
        return True
    if today.weekday() not in WEEKLY_GRACE_WEEKDAYS:
        return False
    return not Path(out_path).exists()


def should_run_monthly(today, out_path, force=False):
    if force:
        return True
    if today.day > MONTHLY_GRACE_DAYS:
        return False
    return not Path(out_path).exists()


def iso_weeks_in_range(start, end):
    """區間內出現過的 ISO 週 → [(label, week_start, week_end), ...]（週界
    夾在區間內）。供月報的逐週 mini 摘要。"""
    weeks = []
    cur = start - timedelta(days=start.weekday())   # 該週週一
    while cur <= end:
        iso = cur.isocalendar()
        label = f'{iso[0]}-W{iso[1]:02d}'
        w_start = max(cur, start)
        w_end = min(cur + timedelta(days=6), end)
        weeks.append((label, w_start, w_end))
        cur += timedelta(days=7)
    return weeks


# ══════════════════════════════════════════════════════════════════
# 前端 manifest（docs/weekly-report.html 的期別清單）
# ══════════════════════════════════════════════════════════════════

def build_manifest_entry(report):
    """從完整報表抽出列表頁需要的輕量摘要（純函式）。"""
    s = report.get('summary') or {}
    entry = {
        'start': report.get('start'),
        'end': report.get('end'),
        'days_covered': report.get('days_covered'),
        'generated_at': report.get('generated_at'),
        'unique_highrisk': s.get('unique_highrisk'),
        'critical': s.get('critical'),
        'cable_loiter_vessels': s.get('cable_loiter_vessels'),
        'cable_loiter_hours_total': s.get('cable_loiter_hours_total'),
        'sanctioned_vessels': s.get('sanctioned_vessels'),
    }
    cov = report.get('coverage') or {}
    if cov.get('known'):
        entry['coverage_quality'] = cov.get('quality')
        entry['coverage_fill_rate'] = cov.get('fill_rate')
    if any(n.get('scope') == 'in_period'
           for n in report.get('method_notes') or []):
        entry['method_change'] = True
    if report.get('week'):
        entry['week'] = report['week']
    if report.get('month'):
        entry['month'] = report['month']
    return entry


def write_manifest(weekly_dir=WEEKLY_DIR, monthly_dir=MONTHLY_DIR):
    """重掃兩個輸出目錄 → docs/reports/weekly/index.json（新→舊）。

    週報頁（docs/weekly-report.html）靠這個檔知道有哪些期別 — 靜態站
    沒有目錄列表。每次 weekly/monthly 產出後重建。
    """
    def collect(d, key):
        items = []
        for p in Path(d).glob('*.json'):
            if p.name == 'index.json':
                continue
            rep = load_json(p, None, expect_type=dict)
            if rep and rep.get(key):
                items.append(build_manifest_entry(rep))
        items.sort(key=lambda e: e.get(key) or '', reverse=True)
        return items

    manifest = {
        'updated_at': datetime.now(timezone.utc).isoformat(),
        'weekly': collect(weekly_dir, 'week'),
        'monthly': collect(monthly_dir, 'month'),
    }
    out = Path(weekly_dir) / 'index.json'
    atomic_write_json(out, manifest)
    print(f'🗂️ manifest：週報 {len(manifest["weekly"])} 期 / '
          f'月報 {len(manifest["monthly"])} 期 → {out}')
    return manifest


# ══════════════════════════════════════════════════════════════════
# CSV
# ══════════════════════════════════════════════════════════════════

def write_report_csv(path, rows):
    """逐船明細 → CSV。utf-8-sig：Excel 直接開啟中文才不會亂碼。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS, extrasaction='ignore')
        w.writeheader()
        for r in rows:
            out = dict(r)
            out['cables_nearby'] = ';'.join(r.get('cables_nearby') or [])
            out['signals'] = ';'.join(r.get('signals') or [])
            out['sanction_programs'] = ';'.join(r.get('sanction_programs') or [])
            for k in ('non_top10_flag', 'sanctioned',
                      'sanction_identity_concealment'):
                out[k] = 1 if r.get(k) else 0
            w.writerow(out)


# ══════════════════════════════════════════════════════════════════
# 執行模式
# ══════════════════════════════════════════════════════════════════

def _today(args):
    if args.date:
        return datetime.strptime(args.date, '%Y-%m-%d').date()
    return datetime.now(timezone.utc).date()


def run_accumulate(args):
    snap = load_json(SNAPSHOT_FILE, None, expect_type=dict)
    if not snap or not snap.get('vessels'):
        # 上游 analyze_suspicious 失敗/未跑：不 cascade，等下一輪
        print(f'⚠️ {SNAPSHOT_FILE} 不存在或為空，跳過累積（上游可能失敗）')
        return 0

    if args.date:
        date_key = args.date
    else:
        date_key = (str(snap.get('updated_at') or '')[:10]
                    or datetime.now(timezone.utc).strftime('%Y-%m-%d'))

    rows = select_daily_highrisk(snap['vessels'])
    print(f'📥 快照 {snap.get("count", len(snap["vessels"]))} 艘高風險'
          f' → 優先排序取 {len(rows)} 艘（{date_key}）')

    # 航程 enrichment：只對入選船跑（port 查表已有 100m 網格快取）
    metas = {}
    tracks = {}
    try:
        import geofence
        from analyze_suspicious import load_track_history
        tracks = load_track_history()
        port_lookup = geofence.is_in_port_cached
    except Exception as e:  # 缺航跡檔等 — voyage 全 null，其餘照常
        print(f'⚠️ 航跡載入失敗，本輪不做航程 enrichment: {e}')
        port_lookup = None
    for row in rows:
        mmsi = str(row.get('mmsi') or '')
        pts = tracks.get(mmsi) if tracks else None
        voyage = (segment_voyages(pts, port_lookup)
                  if pts and port_lookup else empty_voyage())
        metas[mmsi] = {
            'name': row.get('name') or '',
            'type': row.get('vessel_type') or 'unknown',
            'last_lat': row.get('last_lat'),
            'last_lon': row.get('last_lon'),
            'last_seen': row.get('last_seen'),
            'zone': row.get('zone'),
            'voyage': voyage,
        }
        if row.get('sxi'):
            metas[mmsi]['sanction'] = row['sxi']

    acc = load_json(ACCUMULATOR_FILE, None, expect_type=dict)
    if not acc or not isinstance(acc.get('daily'), dict):
        acc = new_accumulator()
    merge_into_accumulator(acc, date_key, rows, metas)
    atomic_write_json(ACCUMULATOR_FILE, acc, compact=True)
    print(f'💾 累積檔更新：{len(acc["daily"])} 天 / '
          f'{len(acc["vessels"])} 艘 → {ACCUMULATOR_FILE}')
    return 0


def _load_accumulator_or_warn():
    acc = load_json(ACCUMULATOR_FILE, None, expect_type=dict)
    if not acc or not isinstance(acc.get('daily'), dict):
        print(f'⚠️ {ACCUMULATOR_FILE} 不存在 — 累積尚未開始（冷啟動）')
        return new_accumulator()
    return acc


def run_weekly(args):
    today = _today(args)
    label, start, end = previous_iso_week(today)
    out_json = WEEKLY_DIR / f'{label}.json'
    if not should_run_weekly(today, out_json, args.force):
        print(f'⏭️ 週報 gate 未達（今天 {today}，目標 {label}，'
              f'檔案存在={out_json.exists()}）— 用 --force 可強制')
        return 0

    acc = _load_accumulator_or_warn()
    segments, cable_name = load_cable_index()
    report = build_period_report(
        acc, start.isoformat(), end.isoformat(), load_mid_flags(),
        {'period': 'weekly', 'week': label},
        snapshot_times=load_snapshot_times(), cable_segments=segments,
        cable_name=cable_name,
        prev_start_key=(start - timedelta(days=7)).isoformat(),
        now=datetime.now(timezone.utc),
        sanction_fallback=load_sanction_fallback())
    if report['days_covered'] < 7:
        print(f'ℹ️ 該週累積僅 {report["days_covered"]} 天（冷啟動/漏跑）— 照常產出')
    atomic_write_json(out_json, report)
    out_csv = WEEKLY_DIR / f'{label}.csv'
    write_report_csv(out_csv, report['vessels'])
    write_manifest()
    print(f'📊 週報 {label}：{report["summary"]["unique_highrisk"]} 艘 / '
          f'熱區 {len(report["hotspots"])} 格 → {out_json} + {out_csv}')
    return 0


def month_trend_from_daily_reports(label, reports_dir=DAILY_REPORTS_DIR):
    """從既有日報系列（docs/reports/YYYY-MM-DD.json）取當月趨勢。"""
    sus, cable = [], []
    for p in sorted(Path(reports_dir).glob(f'{label}-*.json')):
        d = load_json(p, None, expect_type=dict)
        if not d:
            continue
        if isinstance(d.get('suspicious_count'), (int, float)):
            sus.append(d['suspicious_count'])
        if isinstance(d.get('cable_near_count'), (int, float)):
            cable.append(d['cable_near_count'])
    def stats(xs):
        if not xs:
            return None
        return {'avg': round(sum(xs) / len(xs), 1), 'max': max(xs),
                'days': len(xs)}
    return {'suspicious_count': stats(sus), 'cable_near_count': stats(cable)}


def run_monthly(args):
    today = _today(args)
    label, start, end = previous_month(today)
    out_json = MONTHLY_DIR / f'{label}.json'
    if not should_run_monthly(today, out_json, args.force):
        print(f'⏭️ 月報 gate 未達（今天 {today}，目標 {label}，'
              f'檔案存在={out_json.exists()}）— 用 --force 可強制')
        return 0

    acc = _load_accumulator_or_warn()
    segments, cable_name = load_cable_index()
    prev_label, prev_start, _ = previous_month(start)
    report = build_period_report(
        acc, start.isoformat(), end.isoformat(), load_mid_flags(),
        {'period': 'monthly', 'month': label},
        snapshot_times=load_snapshot_times(), cable_segments=segments,
        cable_name=cable_name, prev_start_key=prev_start.isoformat(),
        now=datetime.now(timezone.utc),
        sanction_fallback=load_sanction_fallback())

    # 逐週 mini 摘要（月報素材；一律從日列重算，不讀週檔 — ISO 週跨月界）
    weeks = {}
    for wlabel, w_start, w_end in iso_weeks_in_range(start, end):
        wv, _, wdays = bucket_range(acc, w_start.isoformat(),
                                    w_end.isoformat())
        weeks[wlabel] = {
            'start': w_start.isoformat(), 'end': w_end.isoformat(),
            'days_covered': len(wdays),
            'unique_highrisk': len(wv),
            'critical': sum(1 for v in wv.values()
                            if v['risk_level'] == 'critical'),
        }
    report['weeks'] = weeks
    report['trend'] = month_trend_from_daily_reports(label)

    atomic_write_json(out_json, report)
    out_csv = MONTHLY_DIR / f'{label}.csv'
    write_report_csv(out_csv, report['vessels'])
    write_manifest()
    print(f'📊 月報 {label}：{report["summary"]["unique_highrisk"]} 艘 / '
          f'{len(weeks)} 週 → {out_json} + {out_csv}')
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description='高風險船舶週/月彙整')
    ap.add_argument('--mode', required=True,
                    choices=['accumulate', 'weekly', 'monthly'])
    ap.add_argument('--date', help='覆寫「今天」(YYYY-MM-DD, UTC) — 測試/回填用')
    ap.add_argument('--force', action='store_true',
                    help='跳過日期與輸出檔存在 gate')
    args = ap.parse_args(argv)
    if args.mode == 'accumulate':
        return run_accumulate(args)
    if args.mode == 'weekly':
        return run_weekly(args)
    return run_monthly(args)


if __name__ == '__main__':
    sys.exit(main())
