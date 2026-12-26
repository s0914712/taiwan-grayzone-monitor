"""Tests for src/build_dossiers.py — vessel dossier rows (vessel.html data source).

Pure functions + a tmp_path round trip; no network, stdlib only.
"""
import json
from datetime import datetime, timedelta, timezone

import build_dossiers as bd

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


def classification(mmsi='413000001', score=12, vtype='cargo', **extra):
    c = {
        'mmsi': mmsi,
        'names': ['SHIP A', 'SHIP B'],
        'vessel_type': vtype,
        'risk_score': score,
        'risk_level': 'critical' if score >= 12 else 'high' if score >= 8 else 'medium',
        'raw_score': score,
        'type_multiplier': 1.0,
        'flags': ['海纜鄰近活動：tpkm3'],
        'flags_en': ['Near submarine cable: TPKM3'],
        'excluded': False,
        'total_snapshots': 40,
        'last_lat': 25.1, 'last_lon': 121.3, 'last_seen': '2026-12-25T11:00:00+00:00',
        'geofence': {'zone': 'eez', 'nearest_cable_km': 0.4, 'cable_band': 'within_1km'},
        'cable_details': {
            'cables_nearby': ['tpkm3'], 'min_distance_km': 0.3, 'proximity_points': 9,
            'loiter_slow_hours': 6.5, 'loiter_avg_speed_kn': 1.2,
            'loiter_events': [{'start': '2026-12-20T00:00:00+00:00', 'end': '2026-12-20T06:30:00+00:00',
                               'hours': 6.5, 'center_lat': 25.0, 'center_lon': 121.2,
                               'avg_speed_kn': 1.2, 'min_speed_kn': 0.3, 'points': 7}],
        },
        'ais_anomalies': [{'type': 'identity_change', 'description': '7 天內 3 次身分變更',
                           'description_en': '3 identity changes in 7 days', 'count': 3,
                           'details': [f'name: A → B{i}' for i in range(20)], 'severity': 'high'}],
    }
    c.update(extra)
    return c


# ───────────────────────── eligibility / sharding ─────────────────────────

def test_eligibility_suspicious_or_gov():
    assert bd.is_eligible(classification(score=8))
    assert not bd.is_eligible(classification(score=7))
    assert bd.is_eligible(classification(score=2, vtype='coastguard'))
    assert bd.is_eligible(classification(score=0, vtype='research'))
    assert not bd.is_eligible(classification(score=20, excluded=True))


def test_shard_is_mmsi_mod_13():
    assert bd.shard_of('413000007') == str(413000007 % 13)
    assert bd.shard_of(412000000) == str(412000000 % 13)
    assert bd.shard_of('') == '0' and bd.shard_of('12AB') == '0'
    assert set(bd.SHARDS) == {str(i) for i in range(13)}
    # 結尾 000 的 MMSI 不能全擠在同一片（以末碼分片時正是如此）
    assert len({bd.shard_of(str(m) + '000') for m in range(413000, 413013)}) == 13


# ───────────────────────── evidence indexes ─────────────────────────

def test_index_sts_partner_dedupe_and_order():
    ev_old = {'first_seen': '2026-12-20T01:00:00+00:00', 'last_seen': '2026-12-20T03:00:00+00:00',
              'duration_hours': 2.0, 'classification': 'suspicious', 'risk_score': 70,
              'min_distance_m': 5, 'location': {'lat': 24.0, 'lon': 120.0},
              'vessel1': {'mmsi': '1', 'name': 'ONE', 'type_name': 'tanker'},
              'vessel2': {'mmsi': '2', 'name': 'TWO', 'type_name': 'cargo'}}
    ev_new = dict(ev_old, first_seen='2026-12-24T01:00:00+00:00', last_seen='2026-12-24T05:00:00+00:00')
    idx = bd.index_sts({'active_transfers': [ev_new], 'history': [ev_old, ev_new]})
    assert [e['first'][:10] for e in idx['1']] == ['2026-12-24', '2026-12-20']   # 新→舊、active/history 重疊去重
    assert idx['1'][0]['partner'] == {'mmsi': '2', 'name': 'TWO', 'type': 'cargo'}
    assert idx['2'][0]['partner']['mmsi'] == '1'
    assert bd.index_sts(None) == {}


def test_index_sat_only_rematched_with_sensor():
    m = {'rematched': [{'mmsi': '9', 'date': '2026-12-13', 'pass': 'asc', 'lat': 1, 'lon': 2,
                        'distance_km': 0.5, 'dt_minutes': 10, 'method': 'interpolated'},
                       {'date': '2026-12-13'}],
         'residual_dark': [{'mmsi': '9'}]}
    idx = bd.index_sat(m, 'optical')
    assert list(idx) == ['9']
    assert idx['9'][0]['sensor'] == 'optical' and idx['9'][0]['km'] == 0.5


def test_index_chips_records_partner():
    res = [{'sensor': 'sar', 'date': '2026-12-23', 'img': 'a.jpg', 'found': True, 'in_window': True,
            'vessels': [{'mmsi': '1'}, {'mmsi': '2'}]}]
    idx = bd.index_chips(res)
    assert idx['1'][0]['partner'] == '2' and idx['2'][0]['partner'] == '1'
    assert idx['1'][0]['img'] == 'a.jpg'
    assert bd.index_chips({}) == {}


def test_index_gov_formation_members_exclude_self_and_companions():
    gf = {'active_formations': [{'id': 'GF-1', 'first_seen': 'a', 'last_seen': 'b', 'duration_hours': 8,
                                 'members': [{'mmsi': '10', 'name': 'CCG A', 'category': 'coastguard'},
                                             {'mmsi': '11', 'name': 'HX B', 'category': 'msa'}]}],
          'companions': [{'id': 'GC-1', 'mmsi': '20', 'anchor_mmsi': '10', 'anchor_name': 'CCG A',
                          'anchor_category': 'coastguard', 'duration_hours': 37, 'travel_km': 24.6}]}
    idx = bd.index_gov(gf)
    assert [m['mmsi'] for m in idx['10']['formations'][0]['members']] == ['11']
    assert idx['20']['companions'][0]['anchor']['mmsi'] == '10'


# ───────────────────────── row ─────────────────────────

def test_dossier_row_compacts_and_caps():
    c = classification(sanction_info={'name': 'HENNA', 'imo': '9212929', 'flag': 'Iran',
                                      'programs': ['OFAC'], 'source': 'blacklist', 'built': '2003'},
                       name_aliases=[{'mmsi': str(i), 'invalid': False} for i in range(9)])
    row = bd.dossier_row(c, {'last_imo': '1234567', 'last_callsign': 'BXYZ'},
                         sts=[{'first': 'x'}], assessed_at=NOW.isoformat())
    assert row['mmsi'] == '413000001' and row['name'] == 'SHIP A'
    assert row['imo'] == '1234567' and row['callsign'] == 'BXYZ'
    assert row['listed'] is True and row['active'] is True
    assert row['cable']['events'][0]['hours'] == 6.5
    assert len(row['identity'][0]['details']) == bd.MAX_ID_DETAILS
    assert len(row['aliases']) == bd.MAX_ALIASES
    assert row['sanction']['name'] == 'HENNA' and 'built' not in row['sanction']
    assert row['flags_en'] == ['Near submarine cable: TPKM3']
    assert bd.identity_change_count(row) == 3
    json.dumps(row)  # 必須可序列化


def test_dossier_row_imo_falls_back_to_sanction_record():
    row = bd.dossier_row(classification(sanction_info={'imo': '9212929'}))
    assert row['imo'] == '9212929'


# ───────────────────────── merge / retention ─────────────────────────

def _row(mmsi='1', score=12, at=NOW):
    return bd.dossier_row(classification(mmsi=mmsi, score=score), assessed_at=at.isoformat())


def test_merge_first_listing_sets_timestamps_and_peak():
    out = bd.merge_rows({}, {'1': _row()}, {}, NOW)
    r = out['1']
    assert r['first_listed'] == r['last_listed'] == r['last_in'] == NOW.isoformat()
    assert r['peak'] == {'score': 12, 'level': 'critical', 'at': NOW.isoformat()}


def test_merge_keeps_first_listed_and_highest_peak():
    earlier = NOW - timedelta(days=3)
    prev = bd.merge_rows({}, {'1': _row(score=15, at=earlier)}, {}, earlier)
    out = bd.merge_rows(prev, {'1': _row(score=9)}, {}, NOW)
    r = out['1']
    assert r['first_listed'] == earlier.isoformat()
    assert r['last_listed'] == NOW.isoformat()
    assert r['peak']['score'] == 15 and r['peak']['at'] == earlier.isoformat()


def test_merge_dropped_below_threshold_but_active_uses_current_assessment():
    earlier = NOW - timedelta(days=2)
    prev = bd.merge_rows({}, {'1': _row(score=10, at=earlier)}, {}, earlier)
    cur = _row(score=5)
    out = bd.merge_rows(prev, {}, {'1': cur}, NOW)
    r = out['1']
    assert r['score'] == 5 and r['listed'] is False and r['active'] is True
    assert r['last_listed'] == earlier.isoformat() and r['peak']['score'] == 10
    assert r['last_in'] == earlier.isoformat()          # 保留期從最後一次收錄起算


def test_merge_inactive_vessel_is_frozen_then_expires():
    earlier = NOW - timedelta(days=5)
    prev = bd.merge_rows({}, {'1': _row(at=earlier)}, {}, earlier)
    out = bd.merge_rows(prev, {}, {}, NOW)
    assert out['1']['active'] is False and out['1']['listed'] is False
    assert out['1']['score'] == 12                       # 凍結的評估原封不動
    later = earlier + timedelta(days=bd.RETENTION_DAYS + 1)
    assert bd.merge_rows(out, {}, {}, later) == {}


def test_merge_gov_vessel_retained_without_listing():
    gov = bd.dossier_row(classification(mmsi='5', score=2, vtype='coastguard'), assessed_at=NOW.isoformat())
    prev = bd.merge_rows({}, {'5': gov}, {}, NOW)
    assert prev['5']['first_listed'] is None and prev['5']['peak'] is None
    out = bd.merge_rows(prev, {}, {}, NOW + timedelta(days=3))
    assert out['5']['active'] is False                   # 公務船停播後仍可查 30 天


# ───────────────────────── I/O round trip ─────────────────────────

def test_write_and_reload_all_shards(tmp_path):
    rows = bd.merge_rows({}, {'413000001': _row('413000001'), '413000002': _row('413000002', 9)}, {}, NOW)
    n = bd.write_dossiers(rows, NOW, tmp_path)
    assert n == 2
    files = sorted(p.name for p in tmp_path.iterdir())
    assert files == sorted([f'{s}.json' for s in bd.SHARDS] + ['index.json'])  # 空分片也寫
    shard1 = json.loads((tmp_path / f"{bd.shard_of('413000001')}.json").read_text())
    assert list(shard1['vessels']) == ['413000001']
    idx = json.loads((tmp_path / 'index.json').read_text())
    assert idx['count'] == 2 and idx['listed'] == 2 and idx['threshold'] == 8
    assert [v['mmsi'] for v in idx['vessels']] == ['413000001', '413000002']   # 分數高者在前
    assert bd.load_previous(tmp_path) == json.loads(json.dumps(rows))

    # 下一輪船消失且已過保留期 → 分片被清空，不殘留
    later = NOW + timedelta(days=bd.RETENTION_DAYS + 1)
    bd.write_dossiers(bd.merge_rows(bd.load_previous(tmp_path), {}, {}, later), later, tmp_path)
    assert json.loads((tmp_path / f"{bd.shard_of('413000001')}.json").read_text())['vessels'] == {}


def test_build_and_write_end_to_end(tmp_path, monkeypatch):
    data = tmp_path / 'data'
    data.mkdir()
    (data / 'ship_transfers.json').write_text(json.dumps({'history': [{
        'first_seen': '2026-12-24T01:00:00+00:00', 'last_seen': '2026-12-24T03:00:00+00:00',
        'vessel1': {'mmsi': '413000001'}, 'vessel2': {'mmsi': '777'}}]}))
    monkeypatch.setattr(bd, 'SHIP_TRANSFERS_FILE', data / 'ship_transfers.json')
    monkeypatch.setattr(bd, 'SAR_MATCH_FILES', (('sar', data / 'missing.json'),))
    monkeypatch.setattr(bd, 'STS_CHIPS_FILE', data / 'missing.json')
    monkeypatch.setattr(bd, 'GOV_FORMATIONS_FILE', data / 'missing.json')
    out = tmp_path / 'dossiers'
    n = bd.build_and_write([classification(), classification(mmsi='413000003', score=3)],
                           {'413000001': {'last_imo': '7654321'}}, now=NOW, out_dir=out)
    assert n == 1
    row = json.loads((out / f"{bd.shard_of('413000001')}.json").read_text())['vessels']['413000001']
    assert row['imo'] == '7654321'
    assert row['sts'][0]['partner']['mmsi'] == '777'
    assert '413000003' not in json.loads((out / f"{bd.shard_of('413000003')}.json").read_text())['vessels']
