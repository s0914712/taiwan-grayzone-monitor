#!/usr/bin/env python3
"""船舶卷宗（vessel dossier）資料：把同一艘船分散在各檔的證據併成一列。

為什麼存在：評分細節（旗標、海纜徘徊事件、身分變更、制裁）只在
`suspicious_vessels.json` 的前 50 艘有完整版，旁靠、衛星比對、旁靠切片、
公務船編隊又各在一個檔裡。記者或研究者要查「這艘船到底做了什麼」得自己
跨五個檔 join。這裡在 `analyze_suspicious.py` 結束時把它們併好，前端
`vessel.html?mmsi=…` 只要讀一個分片 + Supabase 航跡。

收錄：本輪分數 ≥8（可疑）或中國公務／科研船。**曾收錄**的船從最後一次
收錄（`last_in`）起保留 `RETENTION_DAYS`（30 天）：已不符條件但仍活躍 →
用本輪評估更新（`listed=false`）；已不在 14 天活躍窗內 → 凍結最後一次評估、
`active=false`。引用卷宗的人才不會在船安靜下來的隔天拿到 404。
`first_listed`／`last_listed`／`peak` 只記分數 ≥8 的期間。

輸出（`docs/dossiers/`，每輪重寫）：
  index.json        目錄頁用的精簡清單
  <0-12>.json       依 int(MMSI) % 13 分 13 片：{mmsi: row}。整份 ~1.5MB，單頁只要
                    讀 ~110KB 的一片；每片每輪都寫（空的也寫），清掉的船不會殘留

stdlib only（update-ais.yml 只裝 requests + pysocks）。
"""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from io_utils import atomic_write_json

OUT_DIR = Path('docs') / 'dossiers'
SHIP_TRANSFERS_FILE = Path('data') / 'ship_transfers.json'
SAR_MATCH_FILES = (('sar', Path('data') / 'sar_ais_matches.json'),
                   ('optical', Path('data') / 'optical_ais_matches.json'))
STS_CHIPS_FILE = Path('docs') / 'sts_chips' / 'results.json'
GOV_FORMATIONS_FILE = Path('data') / 'gov_formations.json'

SCHEMA_VERSION = 1
RETENTION_DAYS = 30
SUSPICIOUS_SCORE = 8
GOV_TYPES = ('coastguard', 'msa', 'rescue', 'research')
SHARD_MOD = 13   # 質數：MMSI 結尾常是 000（Inmarsat 配號），以末碼分片會讓一片吃掉四成
SHARDS = tuple(str(i) for i in range(SHARD_MOD))

MAX_NAMES = 12
MAX_ID_DETAILS = 12
MAX_STS = 12
MAX_SAT = 12
MAX_LOITER = 5
MAX_ALIASES = 5


def _parse_ts(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def shard_of(mmsi):
    """MMSI → 分片名（int(mmsi) % 13）。非數字（理論上不會出現）歸 '0'，不丟資料。

    前端 vessel-dossier.js 的 shardOf() 必須是同一個公式。
    """
    s = str(mmsi)
    return str(int(s) % SHARD_MOD) if s.isdigit() else '0'


def is_eligible(c):
    """本輪是否收錄：可疑（≥8）或中國公務／科研船。"""
    if c.get('excluded'):
        return False
    return (c.get('risk_score', 0) >= SUSPICIOUS_SCORE
            or c.get('vessel_type') in GOV_TYPES)


# ───────────────────────── 外部證據索引（純函式） ─────────────────────────

def _sts_compact(ev, me):
    v1, v2 = ev.get('vessel1') or {}, ev.get('vessel2') or {}
    other = v2 if str(v1.get('mmsi')) == me else v1
    loc = ev.get('location') or {}
    return {
        'first': ev.get('first_seen'),
        'last': ev.get('last_seen'),
        'hours': ev.get('duration_hours'),
        'lat': loc.get('lat'),
        'lon': loc.get('lon'),
        'cls': ev.get('classification'),
        'score': ev.get('risk_score'),
        'dist_m': ev.get('min_distance_m'),
        'partner': {'mmsi': str(other.get('mmsi', '')),
                    'name': other.get('name', ''),
                    'type': other.get('type_name', '')},
    }


def index_sts(transfers):
    """ship_transfers.json → {mmsi: [精簡事件，新→舊]}。"""
    out = {}
    if not isinstance(transfers, dict):
        return out
    for ev in (transfers.get('active_transfers') or []) + (transfers.get('history') or []):
        for key in ('vessel1', 'vessel2'):
            m = str((ev.get(key) or {}).get('mmsi') or '')
            if m:
                out.setdefault(m, []).append(_sts_compact(ev, m))
    for m, evs in out.items():
        # active 與 history 可能重疊同一事件（同一對、同一起點）→ 去重
        seen, uniq = set(), []
        for e in sorted(evs, key=lambda e: e.get('last') or '', reverse=True):
            k = (e['partner']['mmsi'], (e.get('first') or '')[:16])
            if k not in seen:
                seen.add(k)
                uniq.append(e)
        out[m] = uniq[:MAX_STS]
    return out


def index_sat(matches, sensor):
    """sar/optical_ais_matches.json 的 rematched → {mmsi: [衛星看到它的那一刻]}。

    rematched 是「GFW 判為暗船、但本站用航港局 AIS 重比對後確認是這艘船」
    的偵測，所以是這艘船在衛星影像上留下的實體證據（不是暗船）。
    """
    out = {}
    if not isinstance(matches, dict):
        return out
    for r in matches.get('rematched') or []:
        m = str(r.get('mmsi') or '')
        if not m:
            continue
        out.setdefault(m, []).append({
            'sensor': sensor,
            'date': r.get('date'),
            'pass': r.get('pass'),
            'lat': r.get('lat'),
            'lon': r.get('lon'),
            'km': r.get('distance_km'),
            'dt_min': r.get('dt_minutes'),
            'method': r.get('method'),
        })
    return out


def index_chips(results):
    """docs/sts_chips/results.json → {mmsi: [旁靠當下的衛星切片]}。"""
    out = {}
    for r in results if isinstance(results, list) else []:
        vessels = r.get('vessels') or []
        for v in vessels:
            m = str(v.get('mmsi') or '')
            if not m:
                continue
            partner = next((str(o.get('mmsi')) for o in vessels
                            if str(o.get('mmsi')) != m), '')
            out.setdefault(m, []).append({
                'sensor': r.get('sensor'),
                'date': r.get('date'),
                'acquired': r.get('acquired'),
                'in_window': bool(r.get('in_window')),
                'img': r.get('img'),
                'found': bool(r.get('found')),
                'length_m': r.get('length_m'),
                'finding': bool(r.get('finding')),
                'partner': partner,
            })
    return out


def index_gov(formations):
    """gov_formations.json → {mmsi: {'formations': [...], 'companion': {...}}}。"""
    out = {}
    if not isinstance(formations, dict):
        return out
    events = (formations.get('active_formations') or []) + (formations.get('history') or [])
    for f in events:
        members = f.get('members') or []
        for mem in members:
            m = str(mem.get('mmsi') or '')
            if not m:
                continue
            out.setdefault(m, {}).setdefault('formations', []).append({
                'id': f.get('id'),
                'first': f.get('first_seen'),
                'last': f.get('last_seen'),
                'hours': f.get('duration_hours'),
                'escorted_research': bool(f.get('escorted_research')),
                'members': [{'mmsi': str(o.get('mmsi')), 'name': o.get('name', ''),
                             'category': o.get('category', '')}
                            for o in members if str(o.get('mmsi')) != m][:8],
            })
    for c in formations.get('companions') or []:
        m = str(c.get('mmsi') or '')
        if not m:
            continue
        out.setdefault(m, {}).setdefault('companions', []).append({
            'id': c.get('id'),
            'first': c.get('first_seen'),
            'last': c.get('last_seen'),
            'hours': c.get('duration_hours'),
            'anchor': {'mmsi': str(c.get('anchor_mmsi', '')), 'name': c.get('anchor_name', ''),
                       'category': c.get('anchor_category', '')},
            'min_km': c.get('min_distance_km'),
            'travel_km': c.get('travel_km'),
            'dark_h': c.get('max_dark_gap_hours'),
        })
    for rec in out.values():
        for k in ('formations', 'companions'):
            if k in rec:
                rec[k].sort(key=lambda e: e.get('last') or '', reverse=True)
                rec[k] = rec[k][:6]
    return out


# ───────────────────────── 單船列（純函式） ─────────────────────────

def _identity(anomalies):
    out = []
    for a in anomalies or []:
        item = {
            'type': a.get('type'),
            'd': a.get('description', ''),
            'd_en': a.get('description_en', ''),
            'severity': a.get('severity'),
        }
        if a.get('count') is not None:
            item['count'] = a['count']
        det = a.get('details')
        if det:
            item['details'] = list(det)[:MAX_ID_DETAILS]
        out.append(item)
    return out


def identity_change_count(row):
    """身分變更次數：identity_change 的 count，沒有就用船名數 −1。"""
    for a in row.get('identity') or []:
        if a.get('type') == 'identity_change' and a.get('count'):
            return int(a['count'])
    return max(0, len(row.get('names') or []) - 1)


def dossier_row(c, profile=None, sts=None, sat=None, chips=None, gov=None,
                assessed_at=None):
    """一艘船的 classification + 外部證據 → 卷宗列（純函式）。"""
    profile = profile or {}
    names = [n for n in (c.get('names') or []) if n]
    cd = c.get('cable_details') or {}
    gf = c.get('geofence') or {}
    score = c.get('risk_score', 0)
    row = {
        'v': SCHEMA_VERSION,
        'mmsi': str(c.get('mmsi')),
        'name': names[0] if names else '',
        'names': names[:MAX_NAMES],
        'type': c.get('vessel_type', 'unknown'),
        'imo': profile.get('last_imo') or (c.get('sanction_info') or {}).get('imo') or '',
        'callsign': profile.get('last_callsign') or '',
        'score': score,
        'level': c.get('risk_level', 'normal'),
        'raw': c.get('raw_score'),
        'mult': c.get('type_multiplier'),
        'flags': list(c.get('flags') or []),
        'flags_en': list(c.get('flags_en') or []),
        'snapshots': c.get('total_snapshots', 0),
        'assessed_at': assessed_at,
        'listed': score >= SUSPICIOUS_SCORE,
        'active': True,
        'last': {
            'lat': c.get('last_lat'),
            'lon': c.get('last_lon'),
            't': c.get('last_seen'),
            'zone': gf.get('zone'),
            'cable_km': gf.get('nearest_cable_km'),
            'band': gf.get('cable_band'),
        },
        'cable': {
            'min_km': cd.get('min_distance_km'),
            'cables': list(cd.get('cables_nearby') or [])[:6],
            'points': cd.get('proximity_points', 0),
            'loiter_h': cd.get('loiter_slow_hours', 0.0),
            'loiter_kn': cd.get('loiter_avg_speed_kn'),
            'events': [{
                'start': e.get('start'), 'end': e.get('end'), 'hours': e.get('hours'),
                'lat': e.get('center_lat'), 'lon': e.get('center_lon'),
                'kn': e.get('avg_speed_kn'),
            } for e in (cd.get('loiter_events') or [])[:MAX_LOITER]],
        },
        'identity': _identity(c.get('ais_anomalies')),
        'aliases': [a.get('mmsi') for a in (c.get('name_aliases') or [])][:MAX_ALIASES],
        'sanction': None,
        'concealment': bool(c.get('sanction_identity_concealment')),
        'sts': list(sts or []),
        'sat': sorted(sat or [], key=lambda s: s.get('date') or '', reverse=True)[:MAX_SAT],
        'chips': list(chips or []),
        'gov': gov or None,
    }
    si = c.get('sanction_info')
    if si:
        row['sanction'] = {k: si.get(k) for k in
                           ('name', 'imo', 'flag', 'class', 'programs', 'program_dates',
                            'source', 'matched_by') if si.get(k) is not None}
    od = c.get('offshore_loiter_details') or {}
    if c.get('offshore_loitering') and od:
        row['offshore'] = {'days': od.get('loiter_days'), 'lat': od.get('center_lat'),
                           'lon': od.get('center_lon'), 'radius_km': od.get('median_radius_km')}
    sd = c.get('survey_details') or {}
    if c.get('survey_pattern') and sd:
        row['survey'] = {'kind': sd.get('survey_type'), 'legs': sd.get('leg_count'),
                         'lat': sd.get('center_lat'), 'lon': sd.get('center_lon'),
                         'hours': sd.get('span_hours')}
    return row


def merge_rows(prev, fresh, current_by_mmsi, now, retention_days=RETENTION_DAYS):
    """本輪新列 + 上一輪的卷宗 → 本輪要輸出的卷宗（純函式）。

    prev:            上一輪 {mmsi: row}
    fresh:           本輪收錄的 {mmsi: row}（is_eligible 為真者）
    current_by_mmsi: 本輪所有非排除船的 {mmsi: row}（含未達門檻者，用來更新曾列入的船）
    """
    now_iso = now.isoformat()
    cutoff = now - timedelta(days=retention_days)
    out = {}

    def carry(row, old, eligible):
        """沿用上一輪的紀錄：first/last_listed（≥8 的期間）、峰值、last_in（保留期起算點）。"""
        old = old or {}
        first = old.get('first_listed')
        last = old.get('last_listed')
        peak = old.get('peak')
        if row.get('listed'):
            first = first or now_iso
            last = now_iso
            if not peak or row['score'] >= (peak.get('score') or 0):
                peak = {'score': row['score'], 'level': row['level'], 'at': now_iso}
        row['first_listed'] = first
        row['last_listed'] = last
        row['peak'] = peak
        row['last_in'] = now_iso if eligible else (old.get('last_in') or last)
        return row

    for m, row in fresh.items():
        out[m] = carry(row, prev.get(m), True)

    for m, old in prev.items():
        if m in out:
            continue
        last_in = _parse_ts(old.get('last_in') or old.get('last_listed'))
        if not last_in or last_in < cutoff:
            continue                       # 最後一次收錄已超過保留期
        cur = current_by_mmsi.get(m)
        if cur is not None:
            out[m] = carry(cur, old, False)  # 仍活躍、已不符收錄條件：用本輪評估
        else:
            frozen = dict(old)
            frozen['active'] = False       # 已不在 14 天活躍窗：凍結最後一次評估
            frozen['listed'] = False
            out[m] = frozen
    return out


def index_entry(row):
    return {
        'mmsi': row['mmsi'],
        'name': row.get('name', ''),
        'type': row.get('type', 'unknown'),
        'score': row.get('score', 0),
        'level': row.get('level', 'normal'),
        'listed': bool(row.get('listed')),
        'active': bool(row.get('active', True)),
        'last_seen': (row.get('last') or {}).get('t'),
        'peak': (row.get('peak') or {}).get('score'),
        'sts': len(row.get('sts') or []),
        'sat': len(row.get('sat') or []),
        'sanctioned': bool(row.get('sanction')),
    }


# ───────────────────────── I/O ─────────────────────────

def _load(path, default):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def load_previous(out_dir=OUT_DIR):
    prev = {}
    for s in SHARDS:
        data = _load(Path(out_dir) / f'{s}.json', {})
        rows = data.get('vessels') if isinstance(data, dict) else None
        if isinstance(rows, dict):
            prev.update(rows)
    return prev


def write_dossiers(rows, now, out_dir=OUT_DIR):
    out_dir = Path(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    now_iso = now.isoformat()
    shards = {s: {} for s in SHARDS}
    for m in sorted(rows):
        shards[shard_of(m)][m] = rows[m]
    for s, vessels in shards.items():
        atomic_write_json(out_dir / f'{s}.json',
                          {'updated_at': now_iso, 'v': SCHEMA_VERSION, 'vessels': vessels},
                          compact=True)
    entries = sorted((index_entry(r) for r in rows.values()),
                     key=lambda e: (not e['listed'], -e['score'], e['mmsi']))
    atomic_write_json(out_dir / 'index.json', {
        'updated_at': now_iso,
        'v': SCHEMA_VERSION,
        'retention_days': RETENTION_DAYS,
        'threshold': SUSPICIOUS_SCORE,
        'count': len(entries),
        'listed': sum(1 for e in entries if e['listed']),
        'vessels': entries,
    }, compact=True)
    return len(entries)


def build_and_write(classifications, profiles, now=None, out_dir=OUT_DIR):
    """analyze_suspicious.main() 結束時呼叫。回傳寫出的船數。"""
    now = now or datetime.now(timezone.utc)
    now_iso = now.isoformat()
    sts_idx = index_sts(_load(SHIP_TRANSFERS_FILE, {}))
    sat_idx = {}
    for sensor, path in SAR_MATCH_FILES:
        for m, hits in index_sat(_load(path, {}), sensor).items():
            sat_idx.setdefault(m, []).extend(hits)
    chip_idx = index_chips(_load(STS_CHIPS_FILE, []))
    gov_idx = index_gov(_load(GOV_FORMATIONS_FILE, {}))

    prev = load_previous(out_dir)

    def make(c):
        m = str(c.get('mmsi'))
        return dossier_row(c, profiles.get(m), sts=sts_idx.get(m), sat=sat_idx.get(m),
                           chips=chip_idx.get(m), gov=gov_idx.get(m), assessed_at=now_iso)

    fresh, current = {}, {}
    for c in classifications:
        m = str(c.get('mmsi'))
        if is_eligible(c):
            fresh[m] = make(c)
        elif m in prev:
            current[m] = make(c)
    rows = merge_rows(prev, fresh, current, now)
    return write_dossiers(rows, now, out_dir)
