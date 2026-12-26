"""STS 偵測 tier-2 合併修正的回歸測試 — detect_ship_transfers.py

驗證核心缺口已修：偵測器現在合併 tier-1（漁船/公務船）+ tier-2（商船/油輪），
才能抓到**油輪↔油輪的海上轉油（影子船隊）**——先前只讀 tier-1，tanker-to-tanker
STS 永遠偵測不到。
"""
import json

import detect_ship_transfers as dst


def _snap(ts, vessels):
    return {"timestamp": ts, "period_key": ts[:13],  # 同小時共用 period_key
            "vessel_count": len(vessels), "vessels": vessels}


def _v(mmsi, name, lat, lon, typ, speed=0.2):
    return {"mmsi": mmsi, "name": name, "lat": lat, "lon": lon,
            "speed": speed, "heading": 10, "type_name": typ}


# 兩艘油輪並靠 ~9m（0.00008° 緯度）於基隆東北外海（非港內）
def _tanker_A():
    return _v("667001650", "HUIXIN", 25.85000, 121.6000, "tanker")


def _tanker_B():
    return _v("352004775", "WEALTHY", 25.85008, 121.6000, "tanker")


def _times(hours):
    return [f"2026-07-01T{h:02d}:30:00+00:00" for h in hours]


def _patch(monkeypatch, tmp_path, tier1, tier2, snapshot_missing=True):
    t1 = tmp_path / "tier1.json"
    t2 = tmp_path / "tier2.json"
    t1.write_text(json.dumps(tier1), encoding="utf-8")
    t2.write_text(json.dumps(tier2), encoding="utf-8")
    monkeypatch.setattr(dst, "TRACK_HISTORY_FILE", t1)
    monkeypatch.setattr(dst, "TRACK_COMMERCIAL_FILE", t2)
    if snapshot_missing:
        monkeypatch.setattr(dst, "SNAPSHOT_FILE", tmp_path / "no_snapshot.json")


def _pair_keys(events):
    return {ev["pair_key"] for ev in events}


def test_tanker_tanker_sts_detected_via_tier2(monkeypatch, tmp_path):
    """兩艘油輪並靠 3 個時段（4h）→ 合併 tier-2 後偵測到該 STS。"""
    ts = _times([0, 2, 4])
    tier2 = [_snap(t, [_tanker_A(), _tanker_B()]) for t in ts]
    tier1 = [_snap(t, []) for t in ts]  # tier-1 空（無漁船）
    _patch(monkeypatch, tmp_path, tier1, tier2)

    events = dst.process_track_history()
    assert ("352004775", "667001650") in _pair_keys(events)


def test_tanker_sts_invisible_with_tier1_only(monkeypatch, tmp_path):
    """對照組：同樣的油輪只放進 tier-1 掃描來源會不會抓到？
    這裡把 tier-2 清空、油輪只在 tier-1（模擬舊行為的資料流），確認
    偵測邏輯本身沒問題；真正的修正在於 tier-2 也被納入掃描（上一個測試）。"""
    ts = _times([0, 2, 4])
    tier1 = [_snap(t, [_tanker_A(), _tanker_B()]) for t in ts]
    tier2 = [_snap(t, []) for t in ts]
    _patch(monkeypatch, tmp_path, tier1, tier2)

    events = dst.process_track_history()
    assert ("352004775", "667001650") in _pair_keys(events)


def test_tier2_missing_is_noop(monkeypatch, tmp_path):
    """tier-2 檔案不存在時，合併是 no-op，tier-1 配對照常偵測、不報錯。"""
    ts = _times([0, 2, 4])
    tier1 = [_snap(t, [_tanker_A(), _tanker_B()]) for t in ts]
    t1 = tmp_path / "tier1.json"
    t1.write_text(json.dumps(tier1), encoding="utf-8")
    monkeypatch.setattr(dst, "TRACK_HISTORY_FILE", t1)
    monkeypatch.setattr(dst, "TRACK_COMMERCIAL_FILE", tmp_path / "absent.json")
    monkeypatch.setattr(dst, "SNAPSHOT_FILE", tmp_path / "no_snap.json")

    events = dst.process_track_history()  # 不應拋例外
    assert ("352004775", "667001650") in _pair_keys(events)


def test_merge_keys_on_timestamp_not_period_key(monkeypatch, tmp_path):
    """同一 period_key、不同 timestamp 的重跑快照不可被合併 ——
    否則移動中的船會被併在一起灌出假配對。兩艘船在 t=0 相距很遠、
    在同 period_key 的另一時刻各自移動；不同 timestamp 應保持分離。"""
    # 兩艘船從不相鄰 → 各自移動，任一單一 timestamp 內都不並靠
    far_A = _v("111", "A", 25.80, 121.50, "cargo")
    far_B = _v("222", "B", 25.90, 121.70, "cargo")  # ~24km away
    # 同 period_key（同小時）但不同 timestamp 的兩份快照
    tier1 = [
        _snap("2026-07-01T00:10:00+00:00", [far_A, far_B]),
        _snap("2026-07-01T00:50:00+00:00", [far_A, far_B]),
    ]
    tier2 = []
    _patch(monkeypatch, tmp_path, tier1, tier2)

    snaps = dst.load_merged_snapshots()
    # 用 timestamp 當鍵 → 2 份；若誤用 period_key → 會塌成 1 份
    assert len(snaps) == 2


# ── 漁網信標不能當旁靠對象 ────────────────────────────────────────────

def _fv(mmsi, name, lat=24.97156, lon=119.31847, **kw):
    d = {"mmsi": mmsi, "name": name, "lat": lat, "lon": lon,
         "speed": 0.5, "heading": 264.0, "type_name": "fishing"}
    d.update(kw)
    return d


def test_fishing_boat_next_to_its_own_net_beacon_is_not_a_pair():
    """閩泉台漁06609 與沿用母船船名的信標 MINQUANYU06609-10（MMSI 位數不對）。"""
    boat = _fv("412451438", "MINQUANTAIYU06609")
    beacon = _fv("66090010", "MINQUANYU06609-10", lat=24.97161, lon=119.31842,
                type_name="unknown")
    assert dst.find_pairs_in_snapshot([boat, beacon]) == []


def test_two_real_vessels_alongside_still_pair():
    a = _fv("412451438", "MINQUANTAIYU06609")
    b = _fv("413222333", "HAI XING 8", lat=24.97161, lon=119.31842, type_name="tanker")
    assert len(dst.find_pairs_in_snapshot([a, b])) == 1


def test_gov_vessel_with_unassigned_mid_is_kept():
    """海警船播未指配 MID（CHINACOASTGUARD14517 → 400…）仍要能被偵測旁靠。"""
    assert not dst.is_nonvessel_transmitter(
        _fv("400123456", "CHINACOASTGUARD14517", type_name="coastguard"))
    assert dst.is_nonvessel_transmitter(_fv("66090010", "MINQUANYU06609-10"))


def test_same_vessel_two_transponders_is_not_a_pair():
    """同一艘船開兩台 AIS（兩個 MMSI、船名正規化後相同）不是旁靠。"""
    a = _fv("412448294", "MIN PU YU 55558")
    b = _fv("412442367", "MINPUYU55558", lat=24.97157, lon=119.31848, type_name="other")
    assert dst.find_pairs_in_snapshot([a, b]) == []
    c = _fv("412444321", "MINLONGYU66829")
    d = _fv("412466829", "66829", lat=24.97157, lon=119.31848, type_name="unknown")
    assert dst.find_pairs_in_snapshot([c, d]) == []


def test_same_vessel_rule_keeps_different_boats():
    assert not dst.same_vessel({"name": "MIN SHI YU 06979"}, {"name": "MIN SHI YU 06959"})
    assert not dst.same_vessel({"name": "MINLONGYU66829"}, {"name": "829"})      # 太短
    assert not dst.same_vessel({"name": ""}, {"name": ""})


def test_fishing_type_corrected_from_name():
    """MINPUYU 報 other 不算「船種不同」。"""
    a = _fv("412448294", "MINPUYU51868", type_name="other", speed=3)
    b = _fv("412552562", "MINLIANYU60011", speed=3)
    _, _, f = dst.classify_transfer(a, b, 2, None)
    assert "different_types" not in f


def test_fishing_raft_stationary_not_suspicious():
    """兩艘大陸漁船在漁場外併靠靜止 —— 港內／錨地避風的典型樣子，不列可疑。"""
    a = _fv("412448294", "MINLIANYU61498", speed=0.2)
    b = _fv("412552562", "MINLIANYU60011", speed=0.1)
    cls, score, f = dst.classify_transfer(a, b, 5, None)
    assert cls != "suspicious" and "stationary" not in f


def test_cargo_fishing_stationary_still_suspicious():
    a = _fv("412448294", "MINLIANYU61498", speed=0.2)
    b = _fv("412552562", "SHUN LI 998", speed=0.1, type_name="cargo")
    cls, _, f = dst.classify_transfer(a, b, 4, None)
    assert cls == "suspicious" and {"different_types", "stationary"} <= set(f)


def test_tanker_tanker_stationary_still_suspicious():
    a = _fv("667001234", "FUSHUN8", speed=0.2, type_name="tanker")
    b = _fv("631000123", "FU YUN8", speed=0.1, type_name="tanker")
    assert dst.classify_transfer(a, b, 3.5, None)[0] == "suspicious"


# ── 岸邊併靠與公務船併靠（2026-12-26 校正）────────────────────────────

def _cargo(mmsi, name, lat, lon, speed=0.0, **kw):
    return _fv(mmsi, name, lat=lat, lon=lon, speed=speed, type_name="cargo", **kw)


def test_mainland_coastal_berth_is_not_a_pair():
    """溫州外貨輪並排 0.5m、離 1:10m 海岸 0.7km —— 碼頭，不是旁靠（同一處 7 件可疑）。"""
    a = _cargo("412357170", "HUA JIA 998", 27.72577, 120.67760)
    b = _cargo("412756120", "ZHEHAI1186", 27.72580, 120.67762)
    assert dst.find_pairs_in_snapshot([a, b]) == []
    # 同一處但在航行中（≥1kn）就不是靠泊，照常偵測
    a["speed"], b["speed"] = 2.0, 2.0
    assert len(dst.find_pairs_in_snapshot([a, b])) == 1


def test_kinmen_shore_pairs_still_detected():
    """最近的陸地是金門 → 不套岸邊併靠：離島岸邊的大陸船併靠（運砂、走私）要看。"""
    a = _cargo("413111222", "SHA 1", 24.47000, 118.48000)
    b = _cargo("413111333", "SHA 2", 24.47003, 118.48003)
    assert len(dst.find_pairs_in_snapshot([a, b])) == 1


def test_taiwan_jurisdiction_shore_pairs_still_detected():
    """台灣 24 浬內（有基線）不套岸邊併靠。"""
    a = _cargo("413111222", "X 1", 23.20000, 120.05000)
    b = _cargo("413111333", "X 2", 23.20003, 120.05003)
    assert len(dst.find_pairs_in_snapshot([a, b])) == 1


def test_coastal_berth_disabled_without_land_basemap(monkeypatch):
    monkeypatch.setattr(dst.geofence, "_land_rings", [])
    monkeypatch.setattr(dst.geofence, "_shore_cache", {})
    monkeypatch.setattr(dst, "_coastal_berth_cache", {})
    a = _cargo("412357170", "HUA JIA 998", 27.72577, 120.67760)
    b = _cargo("412756120", "ZHEHAI1186", 27.72580, 120.67762)
    assert len(dst.find_pairs_in_snapshot([a, b])) == 1


def test_gov_pair_never_suspicious():
    """兩艘海巡船在基地外並排過夜（HAIXUN08521／0808，4 件可疑）—— 例行勤務。"""
    a = _fv("413096330", "HAIXUN08521", speed=0.0, type_name="msa")
    b = _fv("413096430", "HAIXUN0808", speed=0.0, type_name="msa")
    cls, score, f = dst.classify_transfer(a, b, 8, None)
    assert cls != "suspicious" and "gov_pair" in f
    # 公務船 + 商船照常評
    c = _cargo("412358820", "JIN MA 82", 24.97, 119.32)
    assert dst.classify_transfer(a, c, 8, None)[0] == "suspicious"
