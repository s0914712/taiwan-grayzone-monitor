"""Tests for fetch_gfw_data.build_dark_detection_records (full-precision
unmatched-detection persistence for SAR × AIS re-matching)."""

import json

import fetch_gfw_data as g


def test_matched_records_are_skipped():
    records = [
        {'vesselId': 'abc', 'lat': 24.0, 'lon': 120.0, 'date': '2026-07-01'},
        {'lat': 24.12345, 'lon': 120.54321, 'date': '2026-07-01', 'detections': 2},
    ]
    out = g.build_dark_detection_records(records)
    assert len(out) == 1
    assert out[0]['lat'] == 24.12345          # full precision preserved
    assert out[0]['lon'] == 120.54321
    assert out[0]['detections'] == 2


def test_invalid_coordinates_are_skipped():
    records = [
        {'lat': None, 'lon': 120.0, 'date': '2026-07-01'},
        {'lat': 'x', 'lon': 120.0, 'date': '2026-07-01'},
        {'latitude': 24.5, 'longitude': 121.5, 'date': '2026-07-01'},
    ]
    out = g.build_dark_detection_records(records)
    assert len(out) == 1
    assert out[0]['lat'] == 24.5 and out[0]['lon'] == 121.5


def test_optional_fields_pass_through():
    records = [
        {'lat': 24.0, 'lon': 120.0, 'date': '2026-07-01T00:00:00Z',
         'timestamp': '2026-07-01T09:52:11Z', 'length': 88.5},
        {'lat': 24.1, 'lon': 120.1, 'date': '2026-07-01'},
    ]
    out = g.build_dark_detection_records(records)
    assert out[0]['date'] == '2026-07-01'      # trimmed to YYYY-MM-DD
    assert out[0]['timestamp'] == '2026-07-01T09:52:11Z'
    assert out[0]['length_m'] == 88.5
    assert 'timestamp' not in out[1] and 'length_m' not in out[1]


# ── 空回應保護（2026-07-29 迴歸） ─────────────────────────────────────────
# GFW 回 HTTP 200 但 0 筆，把 2,305 筆的 dark_vessels.json 整份洗成 0，
# 暗船頁全空、統計頁卻還有累積歷史。有既有資料時不得覆寫。

def test_previous_detection_total_reads_existing_file(tmp_path):
    p = tmp_path / 'dark_vessels.json'
    p.write_text(json.dumps({'overall': {'total_detections': 2305}}), encoding='utf-8')
    assert g.previous_detection_total(p) == 2305


def test_previous_detection_total_missing_or_broken_file_is_zero(tmp_path):
    assert g.previous_detection_total(tmp_path / 'nope.json') == 0
    bad = tmp_path / 'bad.json'
    bad.write_text('{not json', encoding='utf-8')
    assert g.previous_detection_total(bad) == 0
    empty = tmp_path / 'empty.json'
    empty.write_text(json.dumps({'overall': {'total_detections': 0}}), encoding='utf-8')
    assert g.previous_detection_total(empty) == 0


# ── 逐日總偵測數（每日暗船「比例」的分母） ────────────────────────────
# Sentinel-1 不是每天過境、每次掃的幅寬也不同，每日暗船「數量」主要反映
# 衛星覆蓋；沒有同日分母就畫不出有意義的趨勢。

def test_total_by_date_counts_every_record_not_just_dark():
    records = [
        {'vesselId': 'a', 'lat': 24.0, 'lon': 120.0, 'date': '2026-09-08'},
        {'lat': 24.1, 'lon': 120.1, 'date': '2026-09-08'},
        {'lat': 24.2, 'lon': 120.2, 'date': '2026-09-08'},
        {'vesselId': 'b', 'lat': 24.3, 'lon': 120.3, 'date': '2026-09-09'},
    ]
    out = g.build_region_summary(records)
    assert out['total_by_date'] == {'2026-09-08': 3, '2026-09-09': 1}
    assert out['dark_by_date'] == {'2026-09-08': 2}
    # 分母涵蓋「有偵測但零暗船」的日子，分子不會
    assert set(out['total_by_date']) - set(out['dark_by_date']) == {'2026-09-09'}


def test_total_by_date_ignores_records_without_date():
    records = [{'lat': 24.0, 'lon': 120.0, 'date': ''},
               {'lat': 24.1, 'lon': 120.1, 'date': '2026-09-08'}]
    out = g.build_region_summary(records)
    assert out['total_by_date'] == {'2026-09-08': 1}
    assert out['total_detections'] == 2      # 總數仍然算進去


# ── 偵測時刻：entryTimestamp（欄位名先前抓錯，永遠拿不到時刻） ────────

def test_entry_timestamp_is_used_when_unambiguous():
    rec = {'entryTimestamp': '2026-09-09T09:52:29Z',
           'exitTimestamp': '2026-09-09T09:52:29Z'}
    assert g.extract_detection_timestamp(rec, '2026-09-09') == '2026-09-09T09:52:29Z'


def test_timestamp_rejected_when_row_covers_multiple_passes():
    # entry != exit → 這列聚合了不只一次成像，時刻不明確
    rec = {'entryTimestamp': '2026-09-09T09:52:29Z',
           'exitTimestamp': '2026-09-09T21:55:03Z'}
    assert g.extract_detection_timestamp(rec, '2026-09-09') is None


def test_timestamp_rejected_when_flattened_to_query_window():
    # 坑 #8：長 date-range 會把 entry/exitTimestamp 壓成整個查詢區間
    rec = {'entryTimestamp': '2026-08-13T00:00:00Z',
           'exitTimestamp': '2026-08-13T00:00:00Z'}
    assert g.extract_detection_timestamp(rec, '2026-09-09') is None


def test_timestamp_requires_a_date_to_check_against():
    rec = {'entryTimestamp': '2026-09-09T09:52:29Z'}
    assert g.extract_detection_timestamp(rec, '') is None


def test_build_dark_detection_records_reads_entry_timestamp():
    records = [
        {'lat': 24.0, 'lon': 120.0, 'date': '2026-09-08',
         'entryTimestamp': '2026-09-08T09:52:11Z',
         'exitTimestamp': '2026-09-08T09:52:11Z'},
        {'lat': 24.1, 'lon': 120.1, 'date': '2026-09-09',
         'entryTimestamp': '2026-09-09T21:55:03Z',
         'exitTimestamp': '2026-09-09T21:55:03Z'},
    ]
    out = g.build_dark_detection_records(records)
    assert [r['timestamp'] for r in out] == ['2026-09-08T09:52:11Z',
                                             '2026-09-09T21:55:03Z']


def test_flattened_timestamps_are_dropped_wholesale():
    # 區間起始日那天會騙過逐列的日期檢查 → 整批防呆必須擋下來
    records = [
        {'lat': 24.0, 'lon': 120.0, 'date': '2026-08-13',
         'entryTimestamp': '2026-08-13T00:00:00Z',
         'exitTimestamp': '2026-08-13T00:00:00Z'},
        {'lat': 24.1, 'lon': 120.1, 'date': '2026-08-20'},
        {'lat': 24.2, 'lon': 120.2, 'date': '2026-09-09'},
    ]
    out = g.build_dark_detection_records(records)
    assert all('timestamp' not in r for r in out)


def test_drop_flattened_keeps_genuinely_single_date_batches():
    # 單日批次（所有偵測都在同一天）不該被誤判成壓平
    dark = [{'date': '2026-09-09', 'timestamp': '2026-09-09T09:52:29Z'},
            {'date': '2026-09-09', 'timestamp': '2026-09-09T09:52:29Z'}]
    assert g.drop_flattened_timestamps(dark) == 2
    assert all('timestamp' in r for r in dark)


# --- matched 篩選（report 端點已不回 vesselId，舊判斷會把全部當暗船） ---

def test_matched_flag_decides_darkness_over_missing_vessel_id():
    lit = {'lat': 23.0, 'lon': 121.0, 'date': '2026-12-01', '_matched': True}
    dark = {'lat': 23.1, 'lon': 121.1, 'date': '2026-12-01', '_matched': False}
    assert g.is_dark_record(dark) and not g.is_dark_record(lit)
    s = g.build_region_summary([lit, dark])
    assert (s['total_detections'], s['dark_vessels'], s['matched_vessels']) == (2, 1, 1)
    assert [r['lat'] for r in g.build_dark_detection_records([lit, dark])] == [23.1]


def test_legacy_vessel_id_rule_still_applies_without_flag():
    assert not g.is_dark_record({'vesselId': 'abc'})
    assert g.is_dark_record({})


class _Resp:
    def __init__(self, rows):
        self.status_code = 200
        self._rows = rows
        self.text = ''

    def json(self):
        return {'entries': [{'ds': self._rows}]}


def test_fetch_split_tags_rows_and_sends_filter(monkeypatch):
    seen = []

    class _S:
        def post(self, url, params, **kw):
            seen.append((params['datasets[0]'], params.get('filters[0]')))
            m = params.get('filters[0]') == "matched='true'"
            return _Resp([{'lat': 1 if m else 2, 'lon': 1, 'date': '2026-12-01'}])

    monkeypatch.setattr(g, 'make_retry_session', lambda: _S())
    rows = g.fetch_split({}, 'a', 'b', g.OPTICAL_DATASET)
    assert seen == [(g.OPTICAL_DATASET, "matched='false'"), (g.OPTICAL_DATASET, "matched='true'")]
    assert [(r['lat'], r['_matched']) for r in rows] == [(2, False), (1, True)]


def test_fetch_split_fails_whole_if_either_half_fails(monkeypatch):
    calls = []

    class _S:
        def post(self, url, params, **kw):
            calls.append(1)
            r = _Resp([])
            if len(calls) == 2:
                r.status_code = 500
            return r

    monkeypatch.setattr(g, 'make_retry_session', lambda: _S())
    assert g.fetch_split({}, 'a', 'b') is None


def test_fetch_optical_keeps_existing_file_on_empty_response(tmp_path, monkeypatch):
    path = tmp_path / 'optical_detections.json'
    path.write_text(json.dumps({'total_detections': 5}), encoding='utf-8')
    monkeypatch.setattr(g, 'OPTICAL_DETECTIONS_PATH', path)
    monkeypatch.setattr(g, 'fetch_split', lambda *a, **k: [])
    assert g.fetch_optical({}, 'a', 'b', {}) is None
    assert json.loads(path.read_text(encoding='utf-8')) == {'total_detections': 5}


def test_fetch_optical_writes_dark_records(tmp_path, monkeypatch):
    path = tmp_path / 'optical_detections.json'
    monkeypatch.setattr(g, 'OPTICAL_DETECTIONS_PATH', path)
    monkeypatch.setattr(g, 'fetch_split', lambda *a, **k: [
        {'lat': 23.0, 'lon': 121.0, 'date': '2026-12-01', '_matched': False},
        {'lat': 23.5, 'lon': 121.5, 'date': '2026-12-01', '_matched': True}])
    out = g.fetch_optical({}, '2026-11-01', '2026-12-01', {})
    saved = json.loads(path.read_text(encoding='utf-8'))
    assert out['sensor'] == saved['sensor'] == 'sentinel-2'
    assert (saved['total_detections'], saved['dark_vessels']) == (2, 1)
    assert [d['lat'] for d in saved['dark_detections']] == [23.0]
