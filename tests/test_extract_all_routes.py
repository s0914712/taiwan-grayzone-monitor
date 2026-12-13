"""extract_all_routes 的 tier-2 健康檢查與 Supabase 上傳範圍（不觸網）。

回歸情境（2026-12-13）：DA SHENG（668116247，油輪，仍在快照裡、評分 18）在
Supabase vessel_routes 查無資料。舊的清除邏輯把「本輪軌跡檔裡沒有」當成過期，
只要某一輪的 tier-2（Actions 快取，不進 git）是冷的或舊的，所有它沒有的商船
就被整列刪掉。
"""
import json
from datetime import datetime, timedelta, timezone

import pytest

import extract_all_routes as ear
import supabase_store

T0 = datetime(2026, 12, 13, 7, 15, tzinfo=timezone.utc)


def _ts(hours_ago):
    return (T0 - timedelta(hours=hours_ago)).isoformat()


def _entry(ts, vessels):
    return {'timestamp': ts, 'vessel_count': len(vessels), 'vessels': vessels}


def _v(mmsi, lat, type_name, name='V'):
    return {'mmsi': mmsi, 'name': name, 'lat': lat, 'lon': 121.6,
            'speed': 0.6, 'heading': 144, 'type_name': type_name}


# 每小時一輪，最近 30h。tier-1 = 漁船，tier-2 = 油輪 DA SHENG。
HOURS = list(range(30, -1, -1))
TIER1 = [_entry(_ts(h), [_v('412446377', 24.0 + h / 100, 'fishing')]) for h in HOURS]
TIER2 = [_entry(_ts(h), [_v('668116247', 25.8 + h / 100, 'tanker', 'DA SHENG')])
         for h in HOURS]


@pytest.fixture
def repo(tmp_path):
    (tmp_path / 'docs').mkdir()
    (tmp_path / 'data').mkdir()

    def write(tier1, tier2):
        (tmp_path / 'docs' / 'ais_track_history.json').write_text(json.dumps(tier1))
        if tier2 is not None:
            (tmp_path / 'data' / 'ais_track_commercial.json').write_text(json.dumps(tier2))
        return tmp_path
    return write


@pytest.fixture
def uploaded(monkeypatch):
    """攔截 push_to_supabase，記下要上傳的列。"""
    sent = []
    monkeypatch.setattr(ear, 'push_to_supabase',
                        lambda rows, skip=False: sent.extend(rows))
    return sent


def _mmsis(rows):
    return sorted(r['mmsi'] for r in rows)


# ── tier2_health ─────────────────────────────────────────────────────────

def test_health_ok_when_tier2_has_every_recent_tier1_snapshot():
    ok, _ = ear.tier2_health([e['timestamp'] for e in TIER1],
                             [e['timestamp'] for e in TIER2])
    assert ok


def test_health_fails_on_cold_tier2():
    ok, reason = ear.tier2_health([e['timestamp'] for e in TIER1], [])
    assert not ok and '冷' in reason


def test_health_fails_on_stale_cache_with_only_this_run_appended():
    # Actions 快取停在 3 天前，本輪 fetch 只 append 了一筆：最新時間戳對得上，
    # 中間缺了本機管線跑的那幾天
    stale = [_ts(72 + h) for h in range(20)] + [_ts(0)]
    ok, reason = ear.tier2_health([e['timestamp'] for e in TIER1], stale)
    assert not ok and '1/25' in reason


def test_health_ignores_older_history_misalignment():
    # 只有 24h 以前的時間戳對不齊（本機冷啟動重建）→ 不影響
    t2 = [_ts(h) for h in range(0, 25)] + [_ts(100 + h) for h in range(10)]
    ok, _ = ear.tier2_health([e['timestamp'] for e in TIER1], t2)
    assert ok


# ── main：上傳範圍 ───────────────────────────────────────────────────────

def test_healthy_run_uploads_both_tiers(repo, uploaded):
    ear.main([], base=str(repo(TIER1, TIER2)))
    assert _mmsis(uploaded) == ['412446377', '668116247']


def test_cold_tier2_uploads_tier1_only_and_cannot_delete_commercial(
        repo, uploaded, monkeypatch, tmp_path):
    base = repo(TIER1, None)  # Actions 快取未命中：tier-2 檔案不存在
    ear.main([], base=str(base))

    # 只在 tier-2 的船不上傳 —— Supabase 上那一列維持上一輪完整版本
    assert _mmsis(uploaded) == ['412446377']
    # 本地檔照常寫（離線工具／vessel-data 後備用）
    assert (base / 'data' / 'vessel_routes' / '412446377.json').exists()

    # 而且清除條件與本輪上傳了哪些船無關：只看 last_seen 是否超過 28 天
    monkeypatch.setenv('SUPABASE_URL', 'https://proj.supabase.co')
    monkeypatch.setenv('SUPABASE_SERVICE_KEY', 'service-key')
    calls = []

    class Session:
        def post(self, url, **kw):
            calls.append(('POST', kw))
            return type('R', (), {'status_code': 201, 'text': ''})()

        def delete(self, url, **kw):
            calls.append(('DELETE', kw))
            return type('R', (), {'status_code': 200, 'text': '',
                                  'headers': {'Content-Range': '*/0'}})()

    monkeypatch.setattr(supabase_store, '_get_session', lambda: Session())
    supabase_store.upsert_routes(uploaded, now=T0)
    delete = next(kw for kind, kw in calls if kind == 'DELETE')
    assert set(delete['params']) == {'last_seen'}
    assert delete['params']['last_seen'] == 'lt.' + (T0 - timedelta(days=28)).isoformat()


def test_stale_tier2_does_not_overwrite_commercial_rows(repo, uploaded):
    stale = [e for e in TIER2 if e['timestamp'] < _ts(26)] + [TIER2[-1]]
    ear.main([], base=str(repo(TIER1, stale)))
    assert _mmsis(uploaded) == ['412446377']


def test_tier1_vessel_keeps_its_tier2_points_when_tier2_partial(repo, uploaded):
    # 同一艘船兩邊都有點（例如身分變更後進 tier-2）：tier-1 有它就照常上傳
    tier2 = [_entry(_ts(40), [_v('412446377', 23.0, 'fishing')])]
    ear.main([], base=str(repo(TIER1, tier2)))
    row = next(r for r in uploaded if r['mmsi'] == '412446377')
    assert row['first_seen'] == _ts(40)
