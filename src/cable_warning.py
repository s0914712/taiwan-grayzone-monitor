#!/usr/bin/env python3
"""
================================================================================
海纜接近預警 — Cable approach early warning (trajectory prediction, phase 2)
================================================================================

問題：哪些船會在未來 6／12／24 小時內「低速進入海纜 5km 內」（與威脅評分的
海纜鄰近 5km、低速 <5kn 同一組門檻）？事件發生後評分才看得到，預警要提前。

模型 = 歷史行為表（pattern of life），由 fit_trajectory_params 同一份
ais-archive 離線擬合（fit_cable_warning.py → data/cable_warning_model.json）：
  P(H 小時內低速入區 | 群組, 0.1° 格, 航向 8 扇區, 航速分箱, 距海纜分帶)
階層式收縮估計：群組整體 → 群組×距離帶×航速 → 群組×格 → 群組×格×航速
→ 群組×格×航速×航向，每層 p = (k + m·p_上層) / (n + m)。資料少的格子自動
退回上層，不會因為 1/1 就給 100%。

為什麼不用運動學外插：回測（test 切分，12h）商船 AUC 距離 0.74 / 等速外插
0.71 / 行為表 0.84；前 1% 警示的精確度 2.8% / 2.5% / 24.8%（基準率 0.9%）。
船在海纜旁是「減速、轉向」進港或錨泊，直線外插抓不到；歷史行為表抓得到。
高分區正是淡水／台北港外、馬祖福澳、澎湖馬公、金門料羅灣 —— 海纜登陸點旁。

兩份清單（docs/cable_warnings.json，shadow 模式，不進評分、不推 LINE；首頁海纜面板
只列商船／公務船的 alerts，船舶卷宗顯示該船自己的預警 —— js/cable-warnings.js）：
  alerts             在海上、海纜 5km 外、最新定位 ≤ MAX_FIX_AGE_H 的船（排除規則同
                     威脅評分：浮標/漁網信標/無效 MMSI，以及台灣船 MID 416），
                     p12 ≥ alert_p（漁船另需已被評為 high/critical 才列）
  unexpected_entries 已在海纜 5km 內低速的船，回看 3–12h 前的入區機率：
                     機率越低 = 越「不該來」—— 不是常態進港錨泊的接近（異常分數）
                     （未驗證，前端不顯示這個分數）
兩者都併入 suspicious_vessels.json 的 risk_score／risk_level／flags。

線上驗證（validation）：每輪把每筆預警記成樣本，24h 後用實際航跡對答案，依群組
（商船／其他／漁船）× p12 分檔累計命中率 → 前端的「實測」句。--replay-days N 可用
現有航跡回放補上上線前的日子（一次性）。

stdlib only（update-ais.yml 只裝 requests + pysocks）。
================================================================================
"""

import argparse
import json
import sys
from bisect import bisect_right
from datetime import datetime, timezone
from pathlib import Path

DATA_DIR = Path('data')
DOCS_DIR = Path('docs')
MODEL_PATH = Path(__file__).resolve().parent.parent / 'data' / 'cable_warning_model.json'
# 只提交 docs/ 一份（每輪 AIS 更新都重寫；比照 cf_radar.json 不放 data/ 雙份撐大 repo）
OUTPUT_PATH = DOCS_DIR / 'cable_warnings.json'
SUSPICIOUS_PATH = DATA_DIR / 'suspicious_vessels.json'
MODEL_VERSION = 1

ZONE_KM = 5.0              # 與 analyze_suspicious.CABLE_PROXIMITY_KM 一致
SLOW_KN = 5.0              # 與 analyze_suspicious.CABLE_LOITER_MAX_KNOTS 一致
HORIZONS_H = (6, 12, 24)
CELL_DEG = 0.1
SPEED_EDGES_KN = (1.0, 5.0, 12.0)    # 分箱：<1 / 1–5 / 5–12 / ≥12
DIST_EDGES_KM = (10.0, 20.0, 40.0)   # 分帶：5–10 / 10–20 / 20–40 / ≥40
SHRINK_M = 10.0
LEVELS = ('gds', 'gc', 'gcs', 'gcsh')   # 由粗到細；最上層 'g' 另外處理

MAX_FIX_AGE_H = 3.0        # 最新定位比快照舊超過 3h 的船不預警（已離開涵蓋範圍）
LOOKBACK_MIN_H = 3.0       # 異常分數回看的時窗
LOOKBACK_MAX_H = 12.0
MAX_ALERTS = 100
MAX_UNEXPECTED = 50
FISHING_ALERT_RISK = {'high', 'critical'}


# =============================================================================
# 特徵
# =============================================================================

def speed_bin(sog):
    v = sog or 0.0
    for i, edge in enumerate(SPEED_EDGES_KN):
        if v < edge:
            return i
    return len(SPEED_EDGES_KN)


def heading_sector(cog):
    if not isinstance(cog, (int, float)) or not 0.0 <= cog < 360.0:
        return -1
    return int(((cog + 22.5) % 360.0) // 45.0)


def dist_band(d_km):
    for i, edge in enumerate(DIST_EDGES_KM):
        if d_km < edge:
            return i
    return len(DIST_EDGES_KM)


def cell_key(lat, lon):
    return f'{round(lat / CELL_DEG) * CELL_DEG:.1f},{round(lon / CELL_DEG) * CELL_DEG:.1f}'


def table_keys(group, lat, lon, cog, sog, d_km):
    """各層的表鍵（由粗到細，對應 LEVELS）。fit 與 predict 共用，保證一致。"""
    c = cell_key(lat, lon)
    sb, hb, db = speed_bin(sog), heading_sector(cog), dist_band(d_km)
    return (
        f'{group}|{db}|{sb}',
        f'{group}|{c}',
        f'{group}|{c}|{sb}',
        f'{group}|{c}|{sb}|{hb}',
    )


def is_entry_event(d_km, sog, in_port):
    """低速入區事件：海纜 5km 內、<5kn、不在港內。"""
    return d_km <= ZONE_KM and (sog or 0.0) < SLOW_KN and not in_port


# =============================================================================
# 模型
# =============================================================================

def load_model(path=MODEL_PATH):
    try:
        model = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(model, dict) or model.get('version') != MODEL_VERSION:
        return None
    if not isinstance(model.get('tables'), dict):
        return None
    return model


def predict(model, group, lat, lon, cog, sog, d_km):
    """回傳 {h: p}，h ∈ model['horizons_h']。表裡每格的值是 [n, k_h1, k_h2, ...]。"""
    tables = model['tables']
    horizons = model['horizons_h']
    m = model.get('shrink_m', SHRINK_M)
    top = tables['g'].get(group) or tables['g'].get('all')
    if not top:
        return {h: 0.0 for h in horizons}
    n0 = top[0]
    ps = [(k + 1.0) / (n0 + 2.0) for k in top[1:]]
    for level, key in zip(LEVELS, table_keys(group, lat, lon, cog, sog, d_km)):
        row = tables.get(level, {}).get(key)
        if not row:
            continue
        n = row[0]
        ps = [(k + m * p) / (n + m) for k, p in zip(row[1:], ps)]
    return {h: p for h, p in zip(horizons, ps)}


# =============================================================================
# 預警
# =============================================================================

def make_excluder():
    """與威脅評分同一套排除規則（analyze_suspicious.EXCLUSION_RULES：浮標、漁網
    信標、MMSI 長度錯誤、未分配 MID…）。只靠 is_nonvessel_ais 會漏掉 `321 12V2`、
    `7V7`、`NETFISHING 7V7` 這類信標 —— 第一版的 'other' 群組警示幾乎全是它們。"""
    from analyze_suspicious import ALIAS_OVERRIDABLE_RULES, check_exclusion_rules
    from fetch_ais_data import classify_gov_vessel

    def excluded(mmsi, name):
        hit, rules = check_exclusion_rules(str(mmsi or ''), [name or ''])
        # 與評分同一個安全閥：只因 MMSI 無效被排除的公務船照常評估
        if hit and all(r['id'] in ALIAS_OVERRIDABLE_RULES for r in rules) \
                and classify_gov_vessel(name, mmsi):
            return False
        return hit
    return excluded


def is_taiwan_flag(mmsi):
    """MID 416：與威脅評分的 flag_taiwan 排除一致，不列入預警。"""
    return str(mmsi).startswith('416')


def build_warnings(tracks, model, cable_dist, in_port, group_of, risk=None, now=None,
                   excluded=None):
    """tracks: {mmsi: {'name','type_name','points':[(t,lat,lon,sog,cog),...]}}（依 t 排序）。

    cable_dist(lat, lon) → km；in_port(lat, lon) → truthy；group_of(track) → 群組。
    risk: {mmsi: {'risk_score','risk_level','risk_flags'}}。excluded(mmsi, name) → 是否排除
    （預設不排除）。台灣船（MID 416）一律不列。回傳輸出 dict。純函式。"""
    risk = risk or {}
    excluded = excluded or (lambda mmsi, name: False)
    if now is None:
        now = max((tr['points'][-1][0] for tr in tracks.values() if tr.get('points')),
                  default=0.0)
    alert_p = model.get('alert_p', 0.2)
    alerts, unexpected = [], []
    scored = 0
    in_zone_slow = 0
    by_group = {}

    for mmsi, tr in tracks.items():
        pts = tr.get('points') or []
        if not pts or is_taiwan_flag(mmsi) or excluded(mmsi, tr.get('name')):
            continue
        last = pts[-1]
        if now - last[0] > MAX_FIX_AGE_H * 3600:
            continue
        if in_port(last[1], last[2]):
            continue
        group = group_of(tr)
        d = cable_dist(last[1], last[2])
        base = {
            'mmsi': mmsi, 'name': tr.get('name', ''), 'group': group,
            'type_name': tr.get('type_name', 'unknown'),
            'lat': round(last[1], 4), 'lon': round(last[2], 4),
            'sog': round(last[3] or 0.0, 1),
            'cog': round(last[4], 1) if isinstance(last[4], (int, float)) else None,
            'dist_km': round(d, 2),
            'last_seen': datetime.fromtimestamp(last[0], timezone.utc).isoformat(),
            **risk.get(mmsi, {}),
        }

        if is_entry_event(d, last[3], False):
            in_zone_slow += 1
            prior = _prior_before_entry(pts, model, cable_dist, in_port, group)
            if prior is not None:
                unexpected.append({**base, **prior})
            continue
        if d <= ZONE_KM:
            continue                      # 在區內但不是低速：過境中，不預警也不算異常

        scored += 1
        p = predict(model, group, last[1], last[2], last[4], last[3], d)
        p12 = p.get(12, max(p.values()))
        if p12 < alert_p:
            continue
        if group == 'fishing' and base.get('risk_level') not in FISHING_ALERT_RISK:
            continue
        by_group[group] = by_group.get(group, 0) + 1
        alerts.append({**base, **{f'p{h}h': round(v, 3) for h, v in p.items()}})

    alerts.sort(key=lambda a: (-a.get('p12h', 0), -(a.get('risk_score') or 0)))
    unexpected.sort(key=lambda a: (a['prior_p'], -(a.get('risk_score') or 0)))
    return {
        'generated_at': datetime.fromtimestamp(now, timezone.utc).isoformat() if now else None,
        'model': {k: model.get(k) for k in ('generated_at', 'train_end', 'horizons_h',
                                             'alert_p', 'metrics')},
        'criteria': {'zone_km': ZONE_KM, 'slow_kn': SLOW_KN,
                     'max_fix_age_h': MAX_FIX_AGE_H,
                     'lookback_h': [LOOKBACK_MIN_H, LOOKBACK_MAX_H]},
        'summary': {
            'vessels_scored': scored,
            'alerts': len(alerts),
            'alerts_by_group': by_group,
            'in_zone_slow': in_zone_slow,
            'unexpected_entries': len(unexpected),
        },
        'alerts': alerts[:MAX_ALERTS],
        'unexpected_entries': unexpected[:MAX_UNEXPECTED],
    }


def _prior_before_entry(pts, model, cable_dist, in_port, group):
    """入區前 3–12h、還在區外且不在港內的最近一點 → 當時預測的入區機率。

    沒有這樣的點（一直在區內、或前面沒資料）→ None：不是「剛進來」，不評。"""
    t_now = pts[-1][0]
    for p in reversed(pts[:-1]):
        dt_h = (t_now - p[0]) / 3600.0
        if dt_h < LOOKBACK_MIN_H:
            continue
        if dt_h > LOOKBACK_MAX_H:
            break
        d = cable_dist(p[1], p[2])
        if d <= ZONE_KM or in_port(p[1], p[2]):
            return None                   # 3h 前就在區內／港內：不是新進入
        probs = predict(model, group, p[1], p[2], p[4], p[3], d)
        h = 6 if dt_h <= 6 else 12
        return {'prior_p': round(probs.get(h, 0.0), 4), 'prior_horizon_h': h,
                'prior_hours_before': round(dt_h, 1), 'prior_dist_km': round(d, 2),
                'prior_lat': round(p[1], 4), 'prior_lon': round(p[2], 4)}
    return None


# =============================================================================
# 線上驗證（出題 → 24h 後對答案）
# =============================================================================
#
# 擬合時的 test 指標是歸檔資料上的數字；前端要寫「預警有幾成真的進去」，就得用
# 上線後的實際結果，不能沿用離線數字。每輪把每筆預警記成一個樣本（船、定位時刻、
# 當時的 p6/p12/p24），之後每輪從航跡補上這艘船在那之後的定位與是否低速入區；
# 樣本滿 24h 就結算進 daily 計數。與離線標籤同一個事件定義（is_entry_event）。
#
# 樣本 = 「每輪、每艘預警船」，與離線指標同一個單位（每個 AIS 點都是樣本）——
# 一艘船在外海以 45% 待了 20 輪都沒進去，就是 20 次落空，這正是校準要看的。
# 同一個定位時刻只算一次（管線重跑、或船沒有新定位時不重複計）。
#
# 只看得到 tier-1/2 航跡與當下快照：只出現在快照裡的船（'other' 群組常見），
# 每輪記下當下那一點，跨輪累積。24h 內完全沒有後續定位的樣本記為「無法判定」，
# 不計入精確度的分母（離線標籤會把它當成沒進去，那樣低估）。
#
# 狀態檔 data/cable_warning_log.json 不提交（gitignore；本機管線持有實體檔）。
# daily 計數另外寫進 docs/cable_warnings.json 的 validation.daily，狀態檔遺失時
# 由它重建 —— 待結算的樣本會丟，但已結算的歷史不會。

LOG_PATH = DATA_DIR / 'cable_warning_log.json'
LOG_VERSION = 1
VALIDATION_HORIZON_H = max(HORIZONS_H)
VALIDATION_WINDOW_DAYS = 30
DAILY_RETENTION_DAYS = 60
TIER_EDGES = (0.2, 0.3, 0.4)        # p12 分檔：alert_p–20% / 20–30% / 30–40% / ≥40%
TALLY_FIELDS = ('n', 'observed', 'hit6', 'hit12', 'hit24', 'sum_p12')


def tier_of(p12):
    for i, edge in enumerate(TIER_EDGES):
        if p12 < edge:
            return i
    return len(TIER_EDGES)


# 計數分組：商船（貨／油／LNG）、漁船、其他（含公務船）。'other' 群組在回放裡以
# `00C`、純數字船名、亂碼、`CT3-5650 11V9` 這類漁網信標為主（排除規則沒抓到的身分），
# 與商船混算會把命中率灌高（回放 ≥40% 檔：商船 47%、other 70%），所以分開計。
TALLY_GROUPS = (('commercial', 'c'), ('other', 'o'), ('fishing', 'f'))


def tally_key(group, p12):
    """'c<tier>' 商船、'f<tier>' 漁船、'o<tier>' 其他（含公務船）。"""
    prefix = {'commercial': 'c', 'fishing': 'f'}.get(group, 'o')
    return f'{prefix}{tier_of(p12)}'


def empty_log():
    return {'v': LOG_VERSION, 'vessels': {}, 'daily': {}}


def _epoch(iso):
    try:
        return datetime.fromisoformat(iso).timestamp()
    except (TypeError, ValueError):
        return None


def _day(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime('%Y-%m-%d')


def update_validation(log, alerts, tracks, cable_dist, in_port, now):
    """出題、補觀測、結算。原地更新 log 並回傳本輪結算的樣本數。純函式（不碰檔案）。

    log['vessels'][mmsi] = {'g': 群組, 's': [[t, p6, p12, p24], ...] 待結算,
                            'o': [[t, 是否低速入區], ...] 最早待結算樣本之後的定位}
    log['daily'][YYYY-MM-DD][tally_key] = [n, observed, hit6, hit12, hit24, sum_p12]
    （日期依樣本的定位時刻 UTC；sum_p12 只加有觀測的樣本，供算平均預測機率）"""
    vessels = log.setdefault('vessels', {})
    daily = log.setdefault('daily', {})
    horizon_s = VALIDATION_HORIZON_H * 3600

    # 1. 出題：本輪每艘預警船一個樣本（同一定位時刻不重複）
    for a in alerts:
        t = _epoch(a.get('last_seen'))
        if t is None:
            continue
        m = str(a['mmsi'])
        v = vessels.setdefault(m, {'g': a.get('group'), 's': [], 'o': []})
        v['g'] = a.get('group') or v.get('g')
        t = int(t)
        if any(s[0] == t for s in v['s']):
            continue
        v['s'].append([t, round(a.get('p6h', 0.0), 3), round(a.get('p12h', 0.0), 3),
                       round(a.get('p24h', 0.0), 3)])

    # 2. 補觀測：最早待結算樣本之後的每個定位，記下是否低速入區
    for m, v in vessels.items():
        if not v['s']:
            continue
        t_min = min(s[0] for s in v['s'])
        known = {o[0] for o in v['o']}
        for p in (tracks.get(m) or {}).get('points') or ():
            t = int(p[0])
            if t <= t_min or t in known:
                continue
            entry = is_entry_event(cable_dist(p[1], p[2]), p[3], in_port(p[1], p[2]))
            v['o'].append([t, int(entry)])
            known.add(t)
        v['o'].sort()

    # 3. 結算：滿 24h 的樣本
    resolved = 0
    for m in list(vessels):
        v = vessels[m]
        keep = []
        for s in v['s']:
            t, p12 = s[0], s[2]
            if t + horizon_s > now:
                keep.append(s)
                continue
            window = [o for o in v['o'] if t < o[0] <= t + horizon_s]
            observed = bool(window)
            hits = [int(any(o[1] for o in window if o[0] <= t + h * 3600)) for h in HORIZONS_H]
            row = daily.setdefault(_day(t), {}).setdefault(
                tally_key(v.get('g'), p12), [0] * len(TALLY_FIELDS))
            row[0] += 1
            row[1] += int(observed)
            for i, hit in enumerate(hits):
                row[2 + i] += hit
            row[5] = round(row[5] + (p12 if observed else 0.0), 3)
            resolved += 1
        v['s'] = keep
        if not keep:
            del vessels[m]
            continue
        t_min = min(s[0] for s in keep)
        v['o'] = [o for o in v['o'] if o[0] > t_min]

    # 4. 修剪 daily
    cutoff = _day(now - DAILY_RETENTION_DAYS * 86400)
    for day in [d for d in daily if d < cutoff]:
        del daily[day]
    return resolved


def summarize_validation(log, now, window_days=VALIDATION_WINDOW_DAYS):
    """最近 window_days 天（依樣本定位日）的命中統計，分非漁船／漁船、依 p12 分檔。

    precision_12h = 12h 內低速入區的樣本 ÷ 有後續觀測的樣本（無觀測者不計）。"""
    cutoff = _day(now - window_days * 86400)
    days = sorted(d for d in (log.get('daily') or {}) if d >= cutoff)
    sums = {}
    for d in days:
        for key, row in log['daily'][d].items():
            acc = sums.setdefault(key, [0] * len(TALLY_FIELDS))
            for i, x in enumerate(row[:len(TALLY_FIELDS)]):
                acc[i] += x

    def block(prefix):
        tiers = []
        total = [0] * len(TALLY_FIELDS)
        for i in range(len(TIER_EDGES) + 1):
            row = sums.get(f'{prefix}{i}', [0] * len(TALLY_FIELDS))
            total = [a + b for a, b in zip(total, row)]
            tiers.append({'tier': i, 'lo': TIER_EDGES[i - 1] if i else None,
                          'hi': TIER_EDGES[i] if i < len(TIER_EDGES) else None,
                          **_rates(row)})
        return {'tiers': tiers, 'total': _rates(total)}

    pending = sum(len(v.get('s') or ()) for v in (log.get('vessels') or {}).values())
    replayed = set(log.get('replay_days') or ())
    return {
        'window_days': window_days,
        'horizon_h': VALIDATION_HORIZON_H,
        'days': len(days),
        'first_day': days[0] if days else None,
        'last_day': days[-1] if days else None,
        'pending': pending,
        'replay_days': sum(1 for d in days if d in replayed),
        **{name: block(prefix) for name, prefix in TALLY_GROUPS},
    }


def _rates(row):
    n, obs, h6, h12, h24, sum_p = row[:len(TALLY_FIELDS)]
    out = {'n': n, 'observed': obs, 'hit6': h6, 'hit12': h12, 'hit24': h24}
    out['precision_12h'] = round(h12 / obs, 3) if obs else None
    out['mean_p12'] = round(sum_p / obs, 3) if obs else None
    return out


def load_log(path=LOG_PATH, previous_output=OUTPUT_PATH):
    """狀態檔 → log；缺檔／壞檔時從上一輪輸出的 validation.daily 重建已結算的歷史。"""
    try:
        log = json.loads(Path(path).read_text(encoding='utf-8'))
        if isinstance(log, dict) and log.get('v') == LOG_VERSION \
                and isinstance(log.get('vessels'), dict) and isinstance(log.get('daily'), dict):
            return log
    except (OSError, ValueError):
        pass
    log = empty_log()
    try:
        prev = json.loads(Path(previous_output).read_text(encoding='utf-8'))
        val = prev.get('validation') or {}
        if isinstance(val.get('daily'), dict):
            log['daily'] = val['daily']
        if isinstance(val.get('replayed'), list):
            log['replay_days'] = val['replayed']
    except (OSError, ValueError, AttributeError):
        pass
    return log


def replay(tracks, model, cable_dist, in_port, group_of, start, end, step_h=1.0,
           risk=None, excluded=None):
    """上線前回放：在 [start, end − 24h] 每 step_h 小時，只用「當時以前」的航跡重跑
    build_warnings（與線上同一套門檻、排除規則），再用之後的航跡結算。

    與線上的差別：看不到只出現在當時快照裡的船（航跡檔沒有它們），漁船的
    risk_level 用的是現在的評分。回傳只含回放結算的 log。"""
    log = empty_log()
    times = {m: [p[0] for p in tr['points']] for m, tr in tracks.items() if tr.get('points')}
    t, last = start, end - VALIDATION_HORIZON_H * 3600
    while t <= last:
        lo = t - MAX_FIX_AGE_H * 3600
        sub = {}
        for m, ts in times.items():
            i = bisect_right(ts, t)
            if i and ts[i - 1] >= lo:
                sub[m] = {**tracks[m], 'points': tracks[m]['points'][:i]}
        res = build_warnings(sub, model, cable_dist, in_port, group_of, risk=risk, now=t,
                             excluded=excluded)
        update_validation(log, res['alerts'], tracks, cable_dist, in_port, now=t)
        t += step_h * 3600
    update_validation(log, [], tracks, cable_dist, in_port, now=end)
    return log


def merge_replay(log, replayed):
    """把回放結算的日子併進 log —— 只補 log 裡還沒有的日子（線上資料優先；重跑不重複計）。
    回傳補進的日數。"""
    added = 0
    days = set(log.get('replay_days') or ())
    for day, tallies in replayed.get('daily', {}).items():
        if day in log['daily']:
            continue
        log['daily'][day] = tallies
        days.add(day)
        added += 1
    log['replay_days'] = sorted(days)
    return added


# =============================================================================
# CLI（update-ais.yml）
# =============================================================================

def make_cable_dist():
    """海纜距離 km，以 0.01° 網格快取（~1km，對 5km 區界足夠）。"""
    import geofence
    cache = {}

    def dist(lat, lon):
        key = (round(lat, 2), round(lon, 2))
        d = cache.get(key)
        if d is None:
            r = geofence.nearest_cable(key[0], key[1], max_band_km=60)['nearest_cable_km']
            d = cache[key] = 999.0 if r is None else r
        return d
    return dist


def load_risk(path=SUSPICIOUS_PATH):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    out = {}
    for v in data.get('all_classifications') or []:
        if isinstance(v, dict) and v.get('mmsi'):
            out[str(v['mmsi'])] = {'risk_score': v.get('risk_score'),
                                   'risk_level': v.get('risk_level'),
                                   'risk_flags': (v.get('flags') or [])[:6]}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description='海纜接近預警（shadow）')
    ap.add_argument('--model', default=str(MODEL_PATH))
    ap.add_argument('--replay-days', type=float, default=0,
                    help='一次性：用現有航跡回放最近 N 天的預警並結算，補進線上驗證（只補還沒有的日子）')
    args = ap.parse_args(argv)

    model = load_model(args.model)
    if model is None:
        print('⚠️ 找不到可用的 cable_warning_model.json，跳過海纜接近預警')
        return 0

    import geofence
    import match_sar_ais
    import trajectory_model
    from io_utils import atomic_write_json

    tracks = match_sar_ais.load_ais_tracks()
    cable_dist = make_cable_dist()
    risk, excluded = load_risk(), make_excluder()

    def group_of(tr):
        return trajectory_model.type_group(tr.get('type_name'), tr.get('gov'), tr.get('name'))

    result = build_warnings(tracks, model, cable_dist, geofence.is_in_port_cached, group_of,
                            risk=risk, excluded=excluded)

    now = _epoch(result.get('generated_at'))
    if now is not None:
        log = load_log()
        if args.replay_days > 0:
            rp = replay(tracks, model, cable_dist, geofence.is_in_port_cached, group_of,
                        start=now - args.replay_days * 86400, end=now, risk=risk,
                        excluded=excluded)
            print(f"🧲 回放 {args.replay_days:g} 天：補進 {merge_replay(log, rp)} 天的結算")
        resolved = update_validation(log, result['alerts'], tracks, cable_dist,
                                     geofence.is_in_port_cached, now)
        result['validation'] = {**summarize_validation(log, now),
                                'replayed': sorted(log.get('replay_days') or ()),
                                'daily': dict(sorted(log['daily'].items()))}
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(LOG_PATH, log, compact=True)
        v = result['validation']['commercial']['total']
        print(f"🧲 預警線上驗證：本輪結算 {resolved} 筆、待結算 {result['validation']['pending']} 筆；"
              f"近 {VALIDATION_WINDOW_DAYS} 天商船 {v['observed']} 筆有後續觀測，"
              f"12h 內入區 {v['hit12']} 筆")

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(OUTPUT_PATH, result, compact=True)
    s = result['summary']
    print(f"🧲 海纜接近預警：評估 {s['vessels_scored']} 艘、預警 {s['alerts']} 艘 "
          f"{s['alerts_by_group']}；區內低速 {s['in_zone_slow']} 艘，"
          f"可回看入區機率 {s['unexpected_entries']} 艘")
    return 0


if __name__ == '__main__':
    sys.exit(main())
