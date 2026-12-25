"""NS-CMIC 監控：OFAC 名單解析、船隊連結規則、警示去重（不連網）。"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import cmic_monitor as C  # noqa: E402
import notify_cmic as N  # noqa: E402

PRIM = (
    '30926,"CNOOC LIMITED",-0- ,"CMIC-EO13959",-0- ,-0- ,-0- ,-0- ,-0- ,-0- ,-0- ,'
    '"Effective Date (CMIC) 02 Aug 2021; Purchase/Sales For Divestment Date (CMIC) 03 Jun 2022; Listing Date (CMIC) 03 Jun 2021."\n'
    '30938,"CHINA STATE SHIPBUILDING CORPORATION LIMITED",-0- ,"CMIC-EO13959",-0- ,-0- ,-0- ,-0- ,-0- ,-0- ,-0- ,"Effective Date (CMIC) 02 Aug 2021."\n'
    '12345,"SOME FSE ENTITY",-0- ,"FSE-IR",-0- ,-0- ,-0- ,-0- ,-0- ,-0- ,-0- ,-0- \n'
)
ALT = '30926,1,"aka","CNOOC LTD",-0- \n30938,2,"aka","CHINA SHIPBUILDING CORPORATION",-0- \n'
NOW = datetime(2026, 12, 25, 1, 0, tzinfo=timezone.utc)


def ofac():
    return {"entities": C.parse_ofac(PRIM, ALT), "fetched_at": C.iso(NOW), "count": 2}


def groups():
    return C.active_groups(json.loads(C.RULES_FILE.read_text(encoding="utf-8")), ofac())


def test_parse_ofac_keeps_only_cmic_with_aliases_and_dates():
    e = C.parse_ofac(PRIM, ALT)
    assert [x["uid"] for x in e] == ["30926", "30938"]
    assert e[0]["aliases"] == ["CNOOC LTD"]
    assert e[0]["effective_date"] == "2021-08-02" and e[0]["divestment_date"] == "2022-06-03"
    assert e[0]["listing_date"] == "2021-06-03"


def test_diff_entities():
    old = [{"uid": "1", "name": "A"}, {"uid": "2", "name": "B"}]
    new = [{"uid": "2", "name": "B"}, {"uid": "3", "name": "C"}]
    assert C.diff_entities(old, new) == {"added": [{"uid": "3", "name": "C"}], "removed": [{"uid": "1", "name": "A"}]}


def test_refresh_ofac_keeps_old_file_on_failure(tmp_path, monkeypatch):
    f = tmp_path / "ofac.json"
    f.write_text(json.dumps({**ofac(), "fetched_at": "2026-12-01T00:00:00Z"}), encoding="utf-8")
    monkeypatch.setattr(C, "OFAC_FILE", f)
    import requests

    def boom(*a, **k):
        raise requests.ConnectionError("offline")
    monkeypatch.setattr(requests, "get", boom)
    cur, change = C.refresh_ofac(fetch=True, now=NOW)
    assert change is None and len(cur["entities"]) == 2 and "offline" in cur["fetch_error"]["error"]


def test_group_disabled_when_parent_delisted():
    ids = {g["id"] for g in groups()}
    assert {"CNOOC", "CSSC"} <= ids and "CCCC" not in ids   # CCCC 的 uid 不在這份測試名單上


def test_name_rules_are_specific():
    g, idx = groups(), C.ofac_name_index(ofac())
    hit = C.link_vessel({"mmsi": "413576750", "name": "HAI YANG SHI YOU 302"}, g, [], {}, idx)
    assert hit["group"] == "CNOOC" and hit["confidence"] == "medium"
    assert C.link_vessel({"mmsi": "413", "name": "HAIYANGSHIYOU262"}, g, [], {}, idx)["group"] == "CNOOC"
    assert C.link_vessel({"mmsi": "477696400", "name": "CSSC GLADSTONE"}, g, [], {}, idx)["group"] == "CSSC"
    for name in ("XIN HAI JIA", "COSLUCKY LAKE", "FU HAI", "TONG CHENG 198"):
        assert C.link_vessel({"mmsi": "1", "name": name}, g, [], {}, idx) is None, name


def test_owner_match_keyword_alias_and_word_boundary():
    g, idx = groups(), C.ofac_name_index(ofac())
    assert C.match_owner("CNOOC Energy Technology & Services Ltd", g, idx)[0] == "CNOOC"
    assert C.match_owner("China Shipbuilding Corporation (HK)", g, idx)[0] == "CSSC"
    assert C.match_owner("CLASSIC MARITIME INC", g, idx) is None          # 不可因 CSIC 子字串命中
    v = {"mmsi": "413302570", "name": "UNNAMED"}
    owners = {"413302570": {"owners": [{"name": "CNOOC ENERGY TECHNOLOGY", "from": "2012-01-01", "to": "2026-10-31"}]}}
    hit = C.link_vessel(v, g, [], owners, idx)
    assert hit["confidence"] == "high" and hit["evidence"][0]["kind"] == "registry"


def test_manual_by_imo_is_high():
    g, idx = groups(), C.ofac_name_index(ofac())
    hit = C.link_vessel({"mmsi": "9", "name": "X", "imo": "9975143"}, g,
                        [{"imo": "9975143", "group": "CNOOC", "source": "Equasis 2026-12"}], {}, idx)
    assert hit == {"group": "CNOOC", "confidence": "high", "evidence": [{"kind": "manual", "detail": "Equasis 2026-12"}]}


def test_alert_reasons():
    base = {"confidence": "medium", "zone": "eez", "nearest_cable_km": 20, "speed": 0.1}
    assert C.alert_reasons(base) == []
    assert C.alert_reasons({**base, "zone": "contiguous_zone"}) == ["zone"]
    assert C.alert_reasons({**base, "nearest_cable_km": 3.2}) == ["cable"]
    assert C.alert_reasons({**base, "nearest_cable_km": 3.2, "speed": 9}) == []   # 高速通過不算逗留


def _setup_run(tmp_path, monkeypatch, vessels):
    for attr, name in (("OFAC_FILE", "ofac.json"), ("OWNER_CACHE", "owners.json"), ("OUT_FILE", "out.json"),
                       ("ALERT_FILE", "cmic/alert.json"), ("SNAPSHOT_FILE", "snap.json")):
        monkeypatch.setattr(C, attr, tmp_path / name)
    (tmp_path / "ofac.json").write_text(json.dumps(ofac()), encoding="utf-8")
    (tmp_path / "snap.json").write_text(json.dumps({"updated_at": "2026-12-25T01:00:00Z", "vessels": vessels}), encoding="utf-8")


def test_run_alerts_once_per_cooldown(tmp_path, monkeypatch):
    v = {"mmsi": "413576750", "name": "HAI YANG SHI YOU 302", "lat": 25.32, "lon": 121.55, "speed": 0.2, "type_name": "other"}
    _setup_run(tmp_path, monkeypatch, [v])
    out = C.run(fetch=False, now=NOW)
    assert out["vessels"][0]["zone"] in C.ALERT_ZONES
    alert = json.loads((tmp_path / "cmic/alert.json").read_text(encoding="utf-8"))
    assert [i["kind"] for i in alert["items"]][:1] == ["zone"] and alert["items"][0]["mmsi"] == "413576750"
    (tmp_path / "cmic/alert.json").unlink()
    out2 = C.run(fetch=False, now=NOW + timedelta(hours=1))
    assert out2["summary"]["new_alerts"] == 0 and not (tmp_path / "cmic/alert.json").exists()
    assert out2["history"]["413576750"]["sightings"] == 2
    out3 = C.run(fetch=False, now=NOW + timedelta(hours=25))
    assert out3["summary"]["new_alerts"] >= 1


def test_run_ignores_unlinked_and_eez(tmp_path, monkeypatch):
    _setup_run(tmp_path, monkeypatch, [
        {"mmsi": "413000001", "name": "XIN HAI JIA", "lat": 25.32, "lon": 121.55, "speed": 0.2},
        {"mmsi": "412303390", "name": "HAIYANGSHIYOU262", "lat": 25.16, "lon": 119.02, "speed": 0.0}])
    out = C.run(fetch=False, now=NOW)
    assert [r["mmsi"] for r in out["vessels"]] == ["412303390"]
    assert out["vessels"][0]["alert_reasons"] == [] and not (tmp_path / "cmic/alert.json").exists()


def test_notify_message():
    alert = {"items": [{"kind": "ofac_change", "date": "2026-12-25", "added": [{"uid": "1", "name": "NEW CO"}], "removed": []},
                       {"kind": "zone", "mmsi": "413576750", "name": "HAI YANG SHI YOU 302", "group": "CNOOC",
                        "confidence": "medium", "zone": "contiguous_zone", "distance_to_baseline_nm": 18.2,
                        "nearest_cable_km": 7.5, "speed": 0.2, "lat": 25.3, "lon": 121.5, "evidence": ["船名 …"]}]}
    msg = N.build_message(alert)
    assert "NEW CO" in msg and "HAI YANG SHI YOU 302" in msg and "鄰接區" in msg and "不是制裁" in msg
    assert N.build_message({"items": []}) is None
