#!/usr/bin/env python3
"""中國公務船異常動態的即時警示（`update-ais.yml` 每輪，stdlib only）。

`detect_gov_formation.py` 只在 12 小時一輪的 update-data 跑，結果只進儀表板；LINE 日報對海巡／海救
只給數量。2026-12-23 第二次「台灣島以東海域海上交通專項執法」（海巡06、海巡01、東海救113 從廈門
編隊南下，經巴士海峽到台灣東南方）我們的 AIS 全程看得到，卻沒有任何即時通知。這支補上三種觸發：

1. 移動編隊 `moving_formation`：`detect_gov_formation.track_formations` 的編隊，最新觀測在本輪
   快照 3h 內、中心位移 ≥50km、成員航速中位數 ≥5 節。2026-11-12 → 12-25 的公務船航跡只有 3 個編隊，
   兩個是福建外海原地停泊（位移 3–8km、0 節），只有這次行動符合。與 48h 內警示過的編隊共用 ≥2 艘
   就不再推（AIS 斷訊後編隊會以新 id 重組）。
2. 進入台灣東部／巴士海峽 `east_entry`（`in_east_region`）：同一段時間只有這次行動與 12-02 的
   海警2307 出現在這片海域。
3. 進入台灣 24 浬 `near_entry`：內水／領海／鄰接區（`geofence.classify_maritime_zone`）。geofence
   沒有金門、馬祖的基線，那裡的海警常態巡弋不會觸發。

2、3 只採可信身分（`credible_identity`）：無效 MMSI 要船名帶舷號。回測（12-17 → 12-25 逐輪重播）：
7 則，唯一誤報是 123456789「COAST GUARD」在澎湖西側 14 浬，已由此排除；編隊警示在出港後 8 小時
（12-23 15:15 台灣時間）發出，東部進入警示另抓到陪同到巴士海峽再折返的海警2102。

2、3 是「進入」語意：同船離開該海域 ≥ `REENTRY_RESET_H` 後再回來才會再推；每輪重看最近
`LOOKBACK_H` 小時的點，管線停擺期間進出的也補得到。港內點一律排除（`load_gov_snapshots`）。

輸出：`data/gov_ops_state.json`（只在有船在區內或有新警示時改變）、有新警示才改寫
`docs/gov_ops/alert.json` → push 後 `gov-ops-line-notify.yml` 以 `notify_gov_ops.py` 推 LINE。
AIS 只收得到離岸約 40–45 浬（台灣東南方約 122.35°E），船開出範圍就會從資料中消失。
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import geofence  # noqa: E402
import detect_gov_formation as dgf  # noqa: E402
from io_utils import atomic_write_json, load_json  # noqa: E402
from analyze_suspicious import has_unassigned_mid, is_malformed_mmsi  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TRACK_FILE = ROOT / "docs" / "ais_track_history.json"
STATE_FILE = ROOT / "data" / "gov_ops_state.json"
ALERT_FILE = ROOT / "docs" / "gov_ops" / "alert.json"

FRESH_H = 3.0                     # 編隊最新觀測距本輪快照超過此時數就不算「進行中」
LOOKBACK_H = 12.0                 # 每輪重看的時窗（補管線停擺期間的進入）
MOVING_MIN_DISPLACEMENT_KM = 50.0
MOVING_MIN_SPEED_KN = 5.0
FORMATION_REALERT_H = 48.0
REENTRY_RESET_H = {"east": 48.0, "near": 24.0}
STATE_KEEP_H = 7 * 24
NEAR_ZONES = ("internal_waters", "territorial_sea", "contiguous_zone")


def in_east_region(lat: float, lon: float) -> bool:
    """台灣東部外海與巴士海峽：中國公務船平常不會出現的海域。

    21.9–25.0°N 取 121.25°E 以東（台灣東岸外），21.9°N 以南取 120.4°E 以東（鵝鑾鼻以南）。
    25°N 以北不算：那是上海—福州航線與東海，公務船每天經過。
    """
    return (21.9 <= lat <= 25.0 and lon >= 121.25) or (19.0 <= lat < 21.9 and lon >= 120.4)


def credible_identity(v: dict) -> bool:
    """無效 MMSI（格式錯或 MID 未指配）要船名帶舷號（≥3 位數字）才算。

    海警14528／14517 在馬祖外廣播 MID 400，是真船；`COAST GUARD`／123456789 這種預設身分
    （2026-12-22 澎湖西側、0 節、只出現一次）不是，否則會誤報「進入 24 浬」。
    """
    m = v.get("mmsi")
    if not (is_malformed_mmsi(m) or has_unassigned_mid(m)):
        return True
    return re.search(r"\d{3,}", v.get("name") or "") is not None


def parse_iso(s):
    if not s:
        return None
    try:
        t = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).isoformat(timespec="seconds")


def zone_of(lat: float, lon: float) -> dict:
    z = geofence.classify_maritime_zone(lat, lon)
    return {"zone": z.get("zone"), "distance_to_baseline_nm": z.get("distance_to_baseline_nm")}


def latest_snapshot_time(track: list) -> dt.datetime | None:
    times = [parse_iso(e.get("timestamp")) for e in track or []]
    times = [t for t in times if t]
    return max(times) if times else None


def moving_formations(snapshots: list, latest: dt.datetime) -> list[dict]:
    out = []
    for f in dgf.track_formations(snapshots):
        last = parse_iso(f["last_seen"])
        if last is None or (latest - last).total_seconds() / 3600 > FRESH_H:
            continue
        if f["centroid_displacement_km"] < MOVING_MIN_DISPLACEMENT_KM:
            continue
        if f["median_speed_kn"] < MOVING_MIN_SPEED_KN:
            continue
        out.append(f)
    return out


def _suppressed(members: set, history: list, now: dt.datetime) -> bool:
    for h in history:
        t = parse_iso(h.get("alerted_at"))
        if t and (now - t).total_seconds() / 3600 < FORMATION_REALERT_H \
                and len(members & set(h.get("members") or [])) >= dgf.FORMATION_MIN_VESSELS:
            return True
    return False


def region_entries(snapshots: list, state: dict, latest: dt.datetime) -> list[dict]:
    """依時間序走過最近 LOOKBACK_H 的公務船點，回傳新的進入事件並更新 state（就地）。"""
    items = []
    since = latest - dt.timedelta(hours=LOOKBACK_H)
    checks = (("east", lambda v, z: in_east_region(v["lat"], v["lon"])),
              ("near", lambda v, z: z["zone"] in NEAR_ZONES))
    for ts, govs in snapshots:
        if ts < since:
            continue
        for v in govs:
            if v.get("lat") is None or v.get("lon") is None or not credible_identity(v):
                continue
            z = zone_of(v["lat"], v["lon"])
            for region, inside in checks:
                if not inside(v, z):
                    continue
                seen = state.setdefault(region, {})
                last = parse_iso(seen.get(v["mmsi"]))
                if last is not None and ts <= last:
                    continue
                if last is None or (ts - last).total_seconds() / 3600 > REENTRY_RESET_H[region]:
                    items.append({"kind": f"{region}_entry", "mmsi": v["mmsi"], "name": v.get("name"),
                                  "category": v.get("category"), "time": iso(ts),
                                  "lat": round(v["lat"], 4), "lon": round(v["lon"], 4),
                                  "speed": v.get("speed"), **z})
                seen[v["mmsi"]] = iso(ts)
    return items


def prune(state: dict, now: dt.datetime) -> None:
    cutoff = now - dt.timedelta(hours=STATE_KEEP_H)
    for region in ("east", "near"):
        state[region] = {m: t for m, t in (state.get(region) or {}).items()
                         if (parse_iso(t) or cutoff) > cutoff}
    state["formations"] = [h for h in state.get("formations") or []
                           if (parse_iso(h.get("alerted_at")) or cutoff) > cutoff]


def evaluate(track: list, state: dict, now: dt.datetime | None = None) -> tuple[list[dict], dict]:
    """純函式核心：tier-1 航跡 + 舊 state → (新警示, 新 state)。供 CLI 與回測共用。"""
    state = {"east": dict(state.get("east") or {}), "near": dict(state.get("near") or {}),
             "formations": list(state.get("formations") or [])}
    latest = latest_snapshot_time(track)
    if latest is None:
        return [], state
    now = now or latest
    snapshots = dgf.load_gov_snapshots(track)

    items = []
    for f in moving_formations(snapshots, latest):
        members = {m["mmsi"] for m in f["members"]}
        if _suppressed(members, state["formations"], now):
            continue
        state["formations"].append({"id": f["id"], "members": sorted(members), "alerted_at": iso(now)})
        items.append({"kind": "moving_formation", "id": f["id"],
                      "members": [{"mmsi": m["mmsi"], "name": m["name"], "category": m["category"]}
                                  for m in f["members"]],
                      "first_seen": f["first_seen"], "last_seen": f["last_seen"],
                      "duration_hours": f["duration_hours"],
                      "displacement_km": f["centroid_displacement_km"],
                      "median_speed_kn": f["median_speed_kn"],
                      "lat": round(f["last_lat"], 4), "lon": round(f["last_lon"], 4),
                      **zone_of(f["last_lat"], f["last_lon"])})
    items += region_entries(snapshots, state, latest)
    prune(state, now)
    return items, state


def run(now: dt.datetime | None = None) -> list[dict]:
    track = load_json(TRACK_FILE, [], label="tier-1", expect_type=list)
    old = load_json(STATE_FILE, {}, label="gov_ops_state", expect_type=dict)
    items, state = evaluate(track, old, now)
    if state != {k: old.get(k) for k in state}:
        atomic_write_json(STATE_FILE, state)
    if items:
        ALERT_FILE.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(ALERT_FILE, {"generated_at": iso(now or dt.datetime.now(dt.timezone.utc)),
                                       "items": items})
    return items


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.parse_args(argv)
    items = run()
    print(f"🚢 公務船異常動態：{len(items)} 則新警示")
    for it in items:
        who = "、".join(m["name"] or m["mmsi"] for m in it["members"]) if it["kind"] == "moving_formation" \
            else (it.get("name") or it["mmsi"])
        print(f"   [{it['kind']}] {who} @ {it['lat']},{it['lon']} {it.get('zone')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
