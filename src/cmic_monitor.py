#!/usr/bin/env python3
"""NS-CMIC 監控 — OFAC 非 SDN「中國軍工複合體企業」名單 × 台灣周邊 AIS。

NS-CMIC（Non-SDN Chinese Military-Industrial Complex Companies List，EO 13959/14032）
是**投資禁令**（美國人不得買賣其公開交易證券），不是封鎖制裁：名單上是 68 家企業，
沒有船。本模組做三件事：

1. **名單監控**：每天從 OFAC Sanctions List Service 抓 consolidated（非 SDN）清單，
   取 program `CMIC-EO13959` → `data/ofac_ns_cmic.json`；新增／移除的企業記進 `changes`。
2. **船隊連結**：把 AIS 船連到名單上的集團，證據分三種，強弱不同：
   - `registry`（高）：GFW 船舶登記的船東名稱命中集團關鍵字或 OFAC 名稱／別名
     （`--owners N` 才查，需 `GFW_API_TOKEN`，結果快取在 `data/cmic_owner_cache.json`）
   - `manual`（高）：`data/cmic_fleet_rules.json` 的 manual 清單（人工查證過的 MMSI／IMO）
   - `name`（中）：集團獨有的命名（海洋石油 HAI YANG SHI YOU、CSSC 開頭…）
   母公司若已不在 OFAC 名單上，該集團的規則自動失效。
3. **動態監控**：連結到的船進入台灣 24 浬（領海／鄰接區／內水），或在海纜 5km 內
   以 <3 節低速逗留 → 寫 `docs/cmic/alert.json`，push 後 `cmic-line-notify.yml` 推 LINE。
   同一艘船同一種警示 24 小時內只推一次。名單異動也推。

輸出 `data/cmic_vessels.json`：當前連結到的船（含法域、海纜距離、證據）、90 天出現紀錄。

  python src/cmic_monitor.py                 # 每輪 AIS 後：名單（逾 20h 才重抓）+ 比對 + 警示
  python src/cmic_monitor.py --owners 150    # 每 12h：另查 150 艘候選船的 GFW 登記船東
  python src/cmic_monitor.py --no-fetch      # 不連網（測試／離線）
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from io_utils import atomic_write_json, load_json  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OFAC_FILE = ROOT / "data" / "ofac_ns_cmic.json"
RULES_FILE = ROOT / "data" / "cmic_fleet_rules.json"
OWNER_CACHE = ROOT / "data" / "cmic_owner_cache.json"
OUT_FILE = ROOT / "data" / "cmic_vessels.json"
ALERT_FILE = ROOT / "docs" / "cmic" / "alert.json"
SNAPSHOT_FILE = ROOT / "data" / "ais_snapshot.json"

SLS = "https://sanctionslistservice.ofac.treas.gov/api/PublicationPreview/exports/"
PROGRAM = "CMIC-EO13959"
OFAC_MAX_AGE_H = 20
OFAC_MIN_ENTITIES = 30          # 少於此數視為抓取／解析失敗，保留舊檔
GFW_SEARCH = "https://gateway.api.globalfishingwatch.org/v3/vessels/search"
OWNER_TTL_DAYS = 90
HISTORY_DAYS = 90
ALERT_COOLDOWN_H = 24
ALERT_ZONES = ("internal_waters", "territorial_sea", "contiguous_zone")
CABLE_ALERT_KM = 5.0
CABLE_ALERT_MAX_KN = 3.0
CONFIDENCE = {"registry": "high", "manual": "high", "name": "medium"}
ZONE_ZH = {"internal_waters": "內水", "territorial_sea": "領海（12 浬內）",
           "contiguous_zone": "鄰接區（24 浬內）", "eez": "專屬經濟海域", "high_seas": "公海",
           "unknown": "未知"}


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(t: dt.datetime) -> str:
    return t.isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_iso(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    try:
        t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def norm(s: str | None) -> str:
    """大寫、標點變空白、壓縮空白：'S.B. Submarine Systems Co., Ltd.' → 'S B SUBMARINE SYSTEMS CO LTD'。"""
    return re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9]+", " ", (s or "").upper())).strip()


def contains_phrase(hay: str, needle: str) -> bool:
    """needle 以完整字詞出現在 hay（皆已 norm）。避免 'CSIC' 命中 'CLASSIC'。"""
    return bool(needle) and f" {needle} " in f" {hay} "


# ── 1. OFAC 名單 ─────────────────────────────────────────────────────────

def _ofac_date(remarks: str, label: str) -> str | None:
    m = re.search(re.escape(label) + r"\s+(\d{1,2} [A-Za-z]{3} \d{4})", remarks or "")
    if not m:
        return None
    try:
        return dt.datetime.strptime(m.group(1), "%d %b %Y").date().isoformat()
    except ValueError:
        return None


def parse_ofac(prim_csv: str, alt_csv: str) -> list[dict]:
    """OFAC consolidated CSV（無標題列；欄 0=ent_num 1=name 3=program 11=remarks）→ NS-CMIC 企業。"""
    aliases: dict[str, list[str]] = {}
    for r in csv.reader(io.StringIO(alt_csv)):
        if len(r) > 3 and r[3].strip() not in ("", "-0-"):
            aliases.setdefault(r[0].strip(), []).append(r[3].strip())
    out = []
    for r in csv.reader(io.StringIO(prim_csv)):
        if len(r) < 4 or PROGRAM not in r[3]:
            continue
        uid = r[0].strip()
        rem = r[11] if len(r) > 11 else ""
        out.append({
            "uid": uid,
            "name": r[1].strip(),
            "aliases": sorted(set(aliases.get(uid, []))),
            "effective_date": _ofac_date(rem, "Effective Date (CMIC)"),
            "divestment_date": _ofac_date(rem, "Purchase/Sales For Divestment Date (CMIC)"),
            "listing_date": _ofac_date(rem, "Listing Date (CMIC)"),
        })
    return sorted(out, key=lambda e: int(e["uid"]) if e["uid"].isdigit() else e["uid"])


def diff_entities(old: list[dict], new: list[dict]) -> dict:
    o = {e["uid"]: e["name"] for e in old}
    n = {e["uid"]: e["name"] for e in new}
    return {"added": [{"uid": u, "name": n[u]} for u in sorted(set(n) - set(o))],
            "removed": [{"uid": u, "name": o[u]} for u in sorted(set(o) - set(n))]}


def refresh_ofac(fetch: bool = True, max_age_h: float = OFAC_MAX_AGE_H, now: dt.datetime | None = None) -> tuple[dict, dict | None]:
    """回傳 (名單檔內容, 本次異動或 None)。抓不到或解析數量異常 → 保留舊檔、記 fetch_error。"""
    now = now or now_utc()
    cur = load_json(OFAC_FILE, {}) or {}
    fetched = parse_iso(cur.get("fetched_at"))
    if not fetch or (fetched and (now - fetched).total_seconds() < max_age_h * 3600 and cur.get("entities")):
        return cur, None
    try:
        import requests
        prim = requests.get(SLS + "CONS_PRIM.CSV", timeout=90)
        alt = requests.get(SLS + "CONS_ALT.CSV", timeout=90)
        prim.raise_for_status()
        alt.raise_for_status()
        ents = parse_ofac(prim.content.decode("utf-8", "replace"), alt.content.decode("utf-8", "replace"))
        if len(ents) < OFAC_MIN_ENTITIES:
            raise ValueError(f"只解析到 {len(ents)} 家，低於 {OFAC_MIN_ENTITIES}")
    except Exception as e:  # noqa: BLE001 — 網路／格式問題都不能中斷 AIS 管線
        print(f"⚠️ OFAC NS-CMIC 名單抓取失敗，沿用舊檔：{e}")
        cur["fetch_error"] = {"at": iso(now), "error": str(e)[:200]}
        if cur:
            atomic_write_json(OFAC_FILE, cur)
        return cur, None
    change = None
    changes = cur.get("changes") or []
    if cur.get("entities"):
        d = diff_entities(cur["entities"], ents)
        if d["added"] or d["removed"]:
            change = {"date": now.date().isoformat(), **d}
            changes = (changes + [change])[-50:]
    out = {
        "source": "OFAC Sanctions List Service — Consolidated (non-SDN) List, program CMIC-EO13959",
        "source_url": SLS + "CONS_PRIM.CSV",
        "note": ("NS-CMIC 是投資禁令（美國人不得買賣其公開交易證券），不是封鎖制裁；"
                 "本專案用來標註與中國軍工體系相關企業的船隊動態。"),
        "fetched_at": iso(now),
        "count": len(ents),
        "entities": ents,
        "changes": changes,
    }
    atomic_write_json(OFAC_FILE, out)
    print(f"✅ OFAC NS-CMIC 名單 {len(ents)} 家" + (f"；異動 +{len(change['added'])} −{len(change['removed'])}" if change else ""))
    return out, change


# ── 2. 船隊連結 ──────────────────────────────────────────────────────────

def active_groups(rules: dict, ofac: dict) -> list[dict]:
    """母公司仍在 OFAC 名單上的集團（名單是空的 → 全部視為有效，避免抓取失敗時整個停擺）。"""
    listed = {e["uid"] for e in ofac.get("entities") or []}
    groups = []
    for g in rules.get("groups") or []:
        if listed and not (set(g.get("ofac_uids") or []) & listed):
            continue
        g = dict(g)
        g["_name_re"] = [re.compile(p) for p in g.get("name_patterns") or []]
        g["_owner_kw"] = [norm(k) for k in g.get("owner_keywords") or []]
        groups.append(g)
    return groups


def ofac_name_index(ofac: dict) -> list[tuple[str, str]]:
    """(norm 名稱或別名, uid)；太短的別名（<5 字元，如縮寫）不收，避免誤中。"""
    idx = []
    for e in ofac.get("entities") or []:
        for n in [e["name"]] + list(e.get("aliases") or []):
            k = norm(n)
            if len(k) >= 5:
                idx.append((k, e["uid"]))
    return idx


def match_owner(owner: str, groups: list[dict], ofac_idx: list[tuple[str, str]]) -> tuple[str, str] | None:
    """船東名稱 → (group_id, 命中字詞)。先比集團關鍵字，再比 OFAC 名稱／別名。"""
    o = norm(owner)
    if not o:
        return None
    for g in groups:
        for kw in g["_owner_kw"]:
            if contains_phrase(o, kw):
                return g["id"], kw
    uid_group = {u: g["id"] for g in groups for u in g.get("ofac_uids") or []}
    for k, uid in ofac_idx:
        if contains_phrase(o, k):
            return uid_group.get(uid, f"OFAC:{uid}"), k
    return None


def link_vessel(v: dict, groups: list[dict], manual: list[dict], owners: dict,
                ofac_idx: list[tuple[str, str]]) -> dict | None:
    """回傳 {group, confidence, evidence[]}；沒有連結 → None。證據取最強的那一種決定 confidence。"""
    mmsi = str(v.get("mmsi") or "")
    imo = str(v.get("imo") or "").strip()
    imo = imo if imo not in ("", "0", "None") else ""
    name = (v.get("name") or "").upper().strip()
    ev, group = [], None
    for m in manual:
        if (m.get("mmsi") and str(m["mmsi"]) == mmsi) or (m.get("imo") and imo and str(m["imo"]) == imo):
            group = group or m.get("group")
            ev.append({"kind": "manual", "detail": m.get("source") or "manual"})
    rec = owners.get(mmsi) or {}
    for o in rec.get("owners") or []:
        hit = match_owner(o.get("name"), groups, ofac_idx)
        if hit:
            group = group or hit[0]
            ev.append({"kind": "registry", "detail": f"GFW 登記船東 {o.get('name')}（{o.get('from') or '?'}–{o.get('to') or '?'}）"})
    for g in groups:
        if any(r.search(name) for r in g["_name_re"]):
            group = group or g["id"]
            ev.append({"kind": "name", "detail": f"船名 {name} 符合 {g['id']} 命名"})
    if not ev:
        return None
    best = min((e["kind"] for e in ev), key=lambda k: ("registry", "manual", "name").index(k))
    return {"group": group, "confidence": CONFIDENCE[best], "evidence": ev}


# ── GFW 登記船東（--owners）──────────────────────────────────────────────

def gfw_owner_lookup(mmsi: str, token: str, session=None) -> dict:
    import requests
    s = session or requests
    r = s.get(GFW_SEARCH, headers={"Authorization": f"Bearer {token}"}, timeout=60,
              params={"query": mmsi, "datasets[0]": "public-global-vessel-identity:latest",
                      "includes[0]": "OWNERSHIP"})
    r.raise_for_status()
    owners, imo, shipname = [], None, None
    for e in r.json().get("entries") or []:
        self_rep = [x for x in e.get("selfReportedInfo") or [] if str(x.get("ssvid")) == mmsi]
        if not self_rep:
            continue
        imo = imo or next((x.get("imo") for x in self_rep if x.get("imo")), None)
        shipname = shipname or self_rep[0].get("shipname")
        for o in e.get("registryOwners") or []:
            owners.append({"name": o.get("name"), "flag": o.get("flag"),
                           "from": (o.get("dateFrom") or "")[:10] or None, "to": (o.get("dateTo") or "")[:10] or None})
    return {"imo": imo, "shipname": shipname, "owners": owners}


def owner_candidates(vessels: list[dict], cache: dict, groups: list[dict], now: dt.datetime) -> list[str]:
    """要查登記船東的 MMSI，依重要性排序：命名規則命中但尚未查證 → 台灣 24 浬／海纜旁 → 其他。
    排除台灣船、漁船、公務船、非 9 位數 MMSI；查過且未過期的跳過。"""
    from geofence import classify_maritime_zone, load_baselines
    base = load_baselines()
    pri = []
    for v in vessels:
        m = str(v.get("mmsi") or "")
        if len(m) != 9 or not m.isdigit() or m.startswith("416"):
            continue
        if v.get("type_name") in ("fishing", "coastguard", "msa", "rescue", "research") or v.get("gov_type"):
            continue
        c = cache.get(m)
        t = parse_iso((c or {}).get("checked_at"))
        if t and (now - t).days < OWNER_TTL_DAYS:
            continue
        name = (v.get("name") or "").upper()
        if any(r.search(name) for g in groups for r in g["_name_re"]):
            p = 0
        elif v.get("lat") is not None and classify_maritime_zone(v["lat"], v["lon"], base)["zone"] in ALERT_ZONES:
            p = 1
        else:
            p = 2
        pri.append((p, m))
    return [m for _, m in sorted(set(pri))]


def refresh_owners(vessels: list[dict], groups: list[dict], budget: int, now: dt.datetime | None = None) -> dict:
    now = now or now_utc()
    cache = load_json(OWNER_CACHE, {}) or {}
    token = os.environ.get("GFW_API_TOKEN")
    if budget <= 0 or not token:
        if budget > 0:
            print("⚠️ 沒有 GFW_API_TOKEN，略過登記船東查詢")
        return cache
    import requests
    sess = requests.Session()
    todo = owner_candidates(vessels, cache, groups, now)[:budget]
    ok = err = 0
    for m in todo:
        try:
            rec = gfw_owner_lookup(m, token, sess)
        except Exception as e:  # noqa: BLE001
            err += 1
            if err >= 5:
                print(f"⚠️ GFW 登記查詢連續失敗，停止：{e}")
                break
            continue
        rec["checked_at"] = iso(now)
        cache[m] = rec
        ok += 1
        time.sleep(0.2)
    cutoff = now - dt.timedelta(days=OWNER_TTL_DAYS * 2)
    cache = {k: v for k, v in cache.items() if (parse_iso(v.get("checked_at")) or now) >= cutoff}
    atomic_write_json(OWNER_CACHE, cache)
    print(f"🔎 GFW 登記船東：查 {ok} 艘（失敗 {err}），快取 {len(cache)} 艘、有船東 {sum(1 for v in cache.values() if v.get('owners'))}")
    return cache


# ── 3. 動態監控 ──────────────────────────────────────────────────────────

def alert_reasons(row: dict) -> list[str]:
    if row["confidence"] not in ("high", "medium"):
        return []
    out = []
    if row.get("zone") in ALERT_ZONES:
        out.append("zone")
    km, sog = row.get("nearest_cable_km"), row.get("speed")
    if km is not None and km <= CABLE_ALERT_KM and (sog is None or sog < CABLE_ALERT_MAX_KN):
        out.append("cable")
    return out


def run(fetch: bool = True, owners_budget: int = 0, now: dt.datetime | None = None) -> dict:
    now = now or now_utc()
    ofac, ofac_change = refresh_ofac(fetch=fetch, now=now)
    rules = load_json(RULES_FILE, {}) or {}
    groups = active_groups(rules, ofac)
    snap = load_json(SNAPSHOT_FILE, {}) or {}
    vessels = snap.get("vessels") or []
    owners = refresh_owners(vessels, groups, owners_budget if fetch else 0, now) if owners_budget else (load_json(OWNER_CACHE, {}) or {})
    idx = ofac_name_index(ofac)
    from geofence import classify_maritime_zone, nearest_cable, load_baselines, load_cable_segments, is_in_port
    base, segs = load_baselines(), load_cable_segments()

    rows = []
    for v in vessels:
        link = link_vessel(v, groups, rules.get("manual") or [], owners, idx)
        if not link or v.get("lat") is None or v.get("lon") is None:
            continue
        lat, lon = float(v["lat"]), float(v["lon"])
        z = classify_maritime_zone(lat, lon, base)
        c = nearest_cable(lat, lon, segs)
        row = {"mmsi": str(v["mmsi"]), "name": v.get("name"), "imo": (owners.get(str(v["mmsi"])) or {}).get("imo") or v.get("imo") or None,
               "type_name": v.get("type_name"), **link,
               "lat": round(lat, 5), "lon": round(lon, 5), "speed": v.get("speed"),
               "zone": z["zone"], "distance_to_baseline_nm": z["distance_to_baseline_nm"],
               "nearest_cable_km": c["nearest_cable_km"], "in_port": bool(is_in_port(lat, lon)),
               "last_update": v.get("last_update") or v.get("record_time")}
        row["alert_reasons"] = [] if row["in_port"] else alert_reasons(row)
        rows.append(row)
    rows.sort(key=lambda r: (not r["alert_reasons"], r["confidence"] != "high",
                             r["distance_to_baseline_nm"] if r["distance_to_baseline_nm"] is not None else 1e9))

    prev = load_json(OUT_FILE, {}) or {}
    hist = prev.get("history") or {}
    zone_rank = {z: i for i, z in enumerate(("internal_waters", "territorial_sea", "contiguous_zone", "eez", "high_seas", "unknown"))}
    for r in rows:
        h = hist.setdefault(r["mmsi"], {"first_seen": iso(now), "sightings": 0})
        h.update(name=r["name"], group=r["group"], confidence=r["confidence"], last_seen=iso(now))
        h["sightings"] = h.get("sightings", 0) + 1
        if zone_rank.get(r["zone"], 9) < zone_rank.get(h.get("closest_zone"), 9):
            h["closest_zone"] = r["zone"]
        if r["nearest_cable_km"] is not None and r["nearest_cable_km"] < (h.get("min_cable_km") or 1e9):
            h["min_cable_km"] = r["nearest_cable_km"]
    cutoff = now - dt.timedelta(days=HISTORY_DAYS)
    hist = {k: h for k, h in hist.items() if (parse_iso(h.get("last_seen")) or now) >= cutoff}

    alerted = {k: t for k, t in (prev.get("alerted") or {}).items()
               if (parse_iso(t) or now) >= now - dt.timedelta(hours=ALERT_COOLDOWN_H)}
    items = []
    for r in rows:
        for reason in r["alert_reasons"]:
            key = f"{r['mmsi']}:{reason}"
            if key in alerted:
                continue
            alerted[key] = iso(now)
            items.append({"kind": reason, **{k: r[k] for k in ("mmsi", "name", "group", "confidence", "lat", "lon", "speed",
                                                             "zone", "distance_to_baseline_nm", "nearest_cable_km")},
                          "evidence": [e["detail"] for e in r["evidence"]][:3]})
    if ofac_change:
        items.insert(0, {"kind": "ofac_change", **ofac_change})
    if items:
        ALERT_FILE.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(ALERT_FILE, {"generated_at": iso(now), "items": items})

    by_group: dict[str, int] = {}
    for r in rows:
        by_group[r["group"]] = by_group.get(r["group"], 0) + 1
    out = {
        "updated_at": iso(now),
        "snapshot_at": snap.get("updated_at"),
        "ofac": {"count": ofac.get("count"), "fetched_at": ofac.get("fetched_at"),
                 "last_change": (ofac.get("changes") or [None])[-1], "fetch_error": ofac.get("fetch_error")},
        "method": ("連結證據：registry＝GFW 登記船東命中（高）、manual＝人工查證（高）、name＝集團獨有命名（中）。"
                   "警示：高／中信度的船進入台灣 24 浬，或在海纜 5km 內 <3 節。NS-CMIC 是投資禁令，不是制裁。"),
        "summary": {"linked_now": len(rows), "by_group": by_group,
                    "in_24nm": sum(1 for r in rows if r["zone"] in ALERT_ZONES and not r["in_port"]),
                    "near_cable": sum(1 for r in rows if "cable" in r["alert_reasons"]),
                    "new_alerts": len(items), "owner_cache": len(owners),
                    "owner_cache_with_owner": sum(1 for o in owners.values() if o.get("owners"))},
        "vessels": rows,
        "history": hist,
        "alerted": alerted,
    }
    atomic_write_json(OUT_FILE, out)
    print(f"✅ NS-CMIC 監控：連結 {len(rows)} 艘 {by_group}；24 浬內 {out['summary']['in_24nm']}、"
          f"海纜旁 {out['summary']['near_cable']}；新警示 {len(items)}")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--owners", type=int, default=0, help="本輪最多查幾艘船的 GFW 登記船東（需 GFW_API_TOKEN）")
    ap.add_argument("--no-fetch", action="store_true", help="不連網：不抓 OFAC、不查 GFW")
    a = ap.parse_args(argv)
    run(fetch=not a.no_fetch, owners_budget=a.owners)
    return 0


if __name__ == "__main__":
    sys.exit(main())
