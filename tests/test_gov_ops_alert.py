"""中國公務船異常動態警示：移動編隊、進入台灣東部、進入 24 浬、身分過濾、去重（不連網）。"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import gov_ops_alert as G  # noqa: E402
import notify_gov_ops as N  # noqa: E402

T0 = datetime(2026, 12, 23, 0, 0, tzinfo=timezone.utc)


def v(mmsi, name, cat, lat, lon, speed=12.0):
    return {"mmsi": mmsi, "name": name, "gov": cat, "type_name": cat, "lat": lat, "lon": lon, "speed": speed}


def entry(h, vessels):
    return {"timestamp": (T0 + timedelta(hours=h)).isoformat(), "vessels": vessels}


def southbound_fleet(hours=8):
    """兩艘海巡 + 一艘海救在台灣海峽南段同行南下（每小時約 25km）。"""
    out = []
    for h in range(hours):
        lat, lon = 23.9 - 0.22 * h, 118.6 + 0.06 * h
        out.append(entry(h, [v("413294310", "HAI XUN 06", "msa", lat, lon),
                             v("412379930", "HAIXUN 01", "msa", lat + 0.01, lon + 0.01),
                             v("413046020", "DONGHAIJIU113", "rescue", lat - 0.01, lon)]))
    return out


def run_all(track, state=None):
    state, seen = state or {}, []
    for i in range(len(track)):
        items, state = G.evaluate(track[:i + 1], state)
        seen += items
    return seen, state


def test_moving_formation_alerts_once_and_is_suppressed_after_reform():
    items, state = run_all(southbound_fleet(8))
    f = [i for i in items if i["kind"] == "moving_formation"]
    assert len(f) == 1
    assert {m["mmsi"] for m in f[0]["members"]} == {"413294310", "412379930", "413046020"}
    assert f[0]["displacement_km"] >= G.MOVING_MIN_DISPLACEMENT_KM
    # 斷訊後以新 id 重組（共用 ≥2 艘）→ 48h 內不再推
    later = [dict(e, timestamp=(T0 + timedelta(hours=20 + k)).isoformat()) for k, e in enumerate(southbound_fleet(8))]
    again, _ = run_all(later, state)
    assert not [i for i in again if i["kind"] == "moving_formation"]


def test_stationary_formation_is_not_alerted():
    track = [entry(h, [v("413000001", "HAIXUN0808", "msa", 25.16, 118.99, 0.0),
                       v("413000002", "CHINACOASTGUARD14506", "coastguard", 25.17, 119.0, 0.0)])
             for h in range(10)]
    items, _ = run_all(track)
    assert items == []


def test_stale_formation_is_not_current():
    track = southbound_fleet(8) + [entry(8 + G.FRESH_H + 1, [v("999000001", "X", "fishing", 20.0, 117.0)])]
    snaps = G.dgf.load_gov_snapshots(track)
    assert G.moving_formations(snaps, G.latest_snapshot_time(track)) == []


def test_east_entry_reentry_semantics():
    inside = [entry(h, [v("413875042", "CHINACOASTGUARD2307", "coastguard", 22.3, 122.3, 5)]) for h in range(3)]
    items, state = run_all(inside)
    assert [i["kind"] for i in items] == ["east_entry"]
    # 22h 後回來（例如開出 AIS 範圍再回來）→ 不重推
    back = [entry(25 + h, [v("413875042", "CHINACOASTGUARD2307", "coastguard", 22.4, 122.3, 5)]) for h in range(2)]
    items, state = run_all(back, state)
    assert items == []
    # 離開 ≥48h 後再進入 → 重推
    again = [entry(80, [v("413875042", "CHINACOASTGUARD2307", "coastguard", 22.4, 122.3, 5)])]
    items, _ = G.evaluate(again, state)
    assert [i["kind"] for i in items] == ["east_entry"]


def test_east_region_bounds():
    assert G.in_east_region(23.27, 122.24)       # 台東外海
    assert G.in_east_region(21.27, 120.75)       # 鵝鑾鼻以南、巴士海峽
    assert not G.in_east_region(23.1, 118.86)    # 台灣海峽南段
    assert not G.in_east_region(25.5, 122.5)     # 25°N 以北：上海—福州航線


def test_near_entry_requires_credible_identity():
    lat, lon = 22.6, 120.1                       # 高雄外海
    assert G.zone_of(lat, lon)["zone"] in G.NEAR_ZONES
    junk = [entry(0, [v("123456789", "COAST GUARD", "coastguard", lat, lon, 0.0)])]
    assert G.evaluate(junk, {})[0] == []
    real = [entry(0, [v("400014528", "CHINACOASTGUARD14528", "coastguard", lat, lon, 6.0)])]
    items = G.evaluate(real, {})[0]
    assert [i["kind"] for i in items] == ["near_entry"]


def test_lookback_window_and_idempotent_rerun():
    old = [entry(0, [v("413875052", "CHINACOASTGUARD2102", "coastguard", 21.27, 120.75)])]
    track = old + [entry(G.LOOKBACK_H + 2, [v("999000001", "X", "fishing", 20.0, 117.0)])]
    assert G.evaluate(track, {})[0] == []        # 進入點早於回看時窗
    recent = [entry(0, [v("413875052", "CHINACOASTGUARD2102", "coastguard", 21.27, 120.75)])]
    items, state = G.evaluate(recent, {})
    assert len(items) == 1
    assert G.evaluate(recent, state)[0] == []    # 同一批點重跑不重推


def test_notify_message():
    items, _ = run_all(southbound_fleet(8) + [entry(8, [v("413294310", "HAI XUN 06", "msa", 21.36, 121.33)])])
    text = N.build_message({"items": items})
    assert "移動中的公務船編隊（3 艘）" in text
    assert "海巡 HAI XUN 06" in text and "進入台灣東部／巴士海峽" in text
    assert "台灣時間" in text and N.COVERAGE_NOTE in text
    assert N.build_message({"items": []}) is None
