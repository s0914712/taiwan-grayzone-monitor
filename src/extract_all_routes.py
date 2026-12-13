#!/usr/bin/env python3
"""
Batch extract vessel routes from track history files.
Reads both tier-1 (ais_track_history.json) and tier-2 (ais_track_commercial.json).
Produces one JSON file per vessel in data/vessel_routes/.
Only vessels with ≥2 distinct positions get a file.
Cleans up stale files for vessels no longer in history.

Supabase rows are pruned by age (last_seen past the 28-day tier-2 window), not
by "absent from this run's files": tier-2 is not in git, and a cold or stale
copy must not wipe commercial vessels (see supabase_store._delete_expired).

When SUPABASE_URL + SUPABASE_SERVICE_KEY are set the same routes are also
upserted into the Supabase `vessel_routes` table, which is what the frontend
reads (the local files remain for offline tooling and as the fallback).

Usage: python extract_all_routes.py [--no-supabase]
"""
import argparse
import json
import os
import glob
from datetime import datetime, timedelta, timezone

import supabase_store
from io_utils import atomic_write_json


def load_track_file(path, all_vessels, source=None):
    """Load a track history JSON and accumulate vessel data.

    Returns the list of entry timestamps (empty if the file is missing or
    malformed). With `source`, each vessel records which file(s) it came from
    in `sources`, so the uploader can tell tier-1 vessels from tier-2-only ones.
    """
    if not os.path.exists(path):
        return []
    print(f'  Reading {path}...')
    with open(path) as f:
        data = json.load(f)
    if not isinstance(data, list):
        return []

    timestamps = []
    for entry in data:
        ts = entry.get('timestamp', '')
        timestamps.append(ts)
        for v in entry.get('vessels', []):
            mmsi = v.get('mmsi')
            if not mmsi:
                continue
            if mmsi not in all_vessels:
                all_vessels[mmsi] = {
                    'name': v.get('name', ''),
                    'type': v.get('type_name', ''),
                    'track': [],
                    'sources': set(),
                }
            rec = all_vessels[mmsi]
            if source:
                rec.setdefault('sources', set()).add(source)
            if not rec['name'] and v.get('name'):
                rec['name'] = v['name']
            if not rec['type'] and v.get('type_name'):
                rec['type'] = v['type_name']
            rec['track'].append({
                't': ts,
                'lat': v.get('lat'),
                'lon': v.get('lon'),
                'speed': v.get('speed', 0),
                'heading': v.get('heading', 0)
            })
    return timestamps


# tier-1 與 tier-2 每輪由 fetch_ais_data.save_all 以同一個時間戳一起 append，
# 所以健康的 tier-2 一定涵蓋 tier-1 近期的每一個時間戳。只看最近 24h：本機
# 冷啟動重建的 tier-2 較舊的部分時間戳可能對不齊，那不影響「現在是否完整」。
TIER2_RECENT_HOURS = 24
TIER2_MIN_COVERAGE = 0.8


def _parse_ts(ts):
    try:
        dt = datetime.fromisoformat(str(ts).replace('Z', '+00:00'))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def tier2_health(tier1_ts, tier2_ts, recent_hours=TIER2_RECENT_HOURS,
                 min_coverage=TIER2_MIN_COVERAGE):
    """判斷 tier-2 是否完整到可以拿來更新商船航跡。回傳 (ok, reason)。

    tier-2 只在 Actions 快取（或本機）裡，不進 git：Actions 的快取可能是冷的
    （檔案不存在）或停在幾天前（本機管線為主後，Actions 很久才跑一次，快取
    裡的 tier-2 缺了本機那幾天，只多了本輪的一筆）。拿這種檔案更新 Supabase，
    會把商船航跡蓋成缺一大段的舊版本。
    """
    if not tier2_ts:
        return False, 'tier-2 檔案不存在或是空的（冷快取）'
    t1 = {d for d in (_parse_ts(t) for t in tier1_ts) if d}
    if not t1:
        return True, 'tier-1 無時間戳，無從比對'
    newest = max(t1)
    recent = {d for d in t1 if d >= newest - timedelta(hours=recent_hours)}
    t2 = {d for d in (_parse_ts(t) for t in tier2_ts) if d}
    covered = len(recent & t2) / len(recent)
    if covered < min_coverage:
        return False, (f'tier-2 只涵蓋 tier-1 近 {recent_hours}h 快照的 '
                       f'{len(recent & t2)}/{len(recent)}（舊快取？）')
    return True, f'tier-2 涵蓋 tier-1 近 {recent_hours}h 快照 {covered:.0%}'


def main(argv=None, base=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--no-supabase', action='store_true',
                        help='只寫本地檔案，跳過 Supabase 上傳')
    args = parser.parse_args(argv)

    base = base or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    # Tier-1 (docs/): committed, frontend fetches it.
    # Tier-2 (data/): pipeline-only, lives in the Actions cache / local host.
    tier1_path = os.path.join(base, 'docs', 'ais_track_history.json')
    tier2_path = os.path.join(base, 'data', 'ais_track_commercial.json')

    all_vessels = {}  # mmsi -> { name, type, track: [points], sources }
    tier1_ts = load_track_file(tier1_path, all_vessels, source='tier1')
    tier2_ts = load_track_file(tier2_path, all_vessels, source='tier2')

    print(f'Found {len(all_vessels)} unique vessels across all track files')
    tier2_ok, tier2_reason = tier2_health(tier1_ts, tier2_ts)
    print(f'  {"✅" if tier2_ok else "⚠️"} {tier2_reason}')

    # Sort tracks by timestamp and deduplicate
    out_dir = os.path.join(base, 'data', 'vessel_routes')
    os.makedirs(out_dir, exist_ok=True)
    written_mmsis = set()
    rows = []

    for mmsi, info in all_vessels.items():
        track = info['track']
        if len(track) < 2:
            continue

        # Sort by timestamp
        track.sort(key=lambda p: p.get('t', ''))

        # Dedup: skip consecutive identical lat/lon, always keep last point
        deduped = [track[0]]
        for i, p in enumerate(track[1:], 1):
            if p['lat'] != deduped[-1]['lat'] or p['lon'] != deduped[-1]['lon']:
                deduped.append(p)
            elif i == len(track) - 1:
                deduped.append(p)

        if len(deduped) < 2:
            continue

        output = {
            'mmsi': mmsi,
            'name': info['name'],
            'imo': '',
            'flag': '',
            'type': info['type'],
            'track': deduped
        }

        out_path = os.path.join(out_dir, f'{mmsi}.json')
        atomic_write_json(out_path, output, compact=True)
        written_mmsis.add(mmsi)
        # tier-2 不完整時，只出現在 tier-2 的船不上傳：Supabase 上那一列保持
        # 上一輪完整 tier-2 寫的版本（過期由 last_seen 決定，不會因此被刪）。
        if tier2_ok or 'tier1' in info.get('sources', ()):
            rows.append(supabase_store.route_row(
                mmsi, info['name'], '', '', info['type'], deduped))

    # Clean stale files
    removed = 0
    for path in glob.glob(os.path.join(out_dir, '*.json')):
        stem = os.path.splitext(os.path.basename(path))[0]
        if stem not in written_mmsis:
            os.remove(path)
            removed += 1

    print(f'Wrote {len(written_mmsis)} route files, removed {removed} stale files')
    if not tier2_ok:
        print(f'  ⏭️  tier-2 不完整：只上傳含 tier-1 點的 {len(rows)} 艘，'
              f'略過 {len(written_mmsis) - len(rows)} 艘只在 tier-2 的船')

    push_to_supabase(rows, skip=args.no_supabase)


def push_to_supabase(rows, skip=False):
    """把航跡列 upsert 到 Supabase；未設定或失敗時只警告，不中斷 pipeline。

    上傳失敗不該讓整條 AIS pipeline 失敗——本地檔案與 vessel-data 分支仍是
    可用的後備來源，前端也會自動退回它們。
    """
    if skip:
        print('  ⏭️  --no-supabase：跳過上傳')
        return
    if not supabase_store.is_configured(write=True):
        print('  ⏭️  SUPABASE_URL / SUPABASE_SERVICE_KEY 未設定，跳過上傳')
        return
    try:
        upserted, deleted = supabase_store.upsert_routes(rows)
        print(f'  ☁️  Supabase vessel_routes: upsert {upserted} 列, '
              f'清除過期 {deleted} 列')
    except Exception as e:
        print(f'  ⚠️ Supabase 上傳失敗（保留本地檔案作為後備）: {e}')


if __name__ == '__main__':
    main()
