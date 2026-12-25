#!/usr/bin/env python3
"""中國公務船異常動態的即時 LINE 通知（`gov-ops-line-notify.yml`，`docs/gov_ops/alert.json` 被 push 時觸發）。

alert.json 由 `gov_ops_alert.py` 只在有新警示時改寫：移動中的公務船編隊、公務船進入台灣東部／巴士海峽、
公務船進入台灣 24 浬。一次 push 推一則文字。只用 requests 直接 POST（不 import SendMessage）。`--dry-run` 只印。
"""
import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALERT = ROOT / "docs" / "gov_ops" / "alert.json"
SITE = "https://s0914712.github.io/taiwan-grayzone-monitor/"
CAT_ZH = {"coastguard": "海警", "msa": "海巡", "rescue": "海救", "research": "科研"}
ZONE_ZH = {"internal_waters": "內水", "territorial_sea": "領海", "contiguous_zone": "鄰接區",
           "eez": "經濟海域", "high_seas": "公海", "unknown": "未知海域"}
TW = dt.timezone(dt.timedelta(hours=8))
MAX_ITEMS = 10
COVERAGE_NOTE = "AIS 只收得到離岸約 40–45 浬；船開出範圍就會從資料中消失，不代表已經離開。"


def tw_time(s: str | None) -> str:
    if not s:
        return "?"
    t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    return t.astimezone(TW).strftime("%m/%d %H:%M")


def where(it: dict) -> str:
    z = ZONE_ZH.get(it.get("zone"), it.get("zone") or "?")
    d = it.get("distance_to_baseline_nm")
    pos = f"{it['lat']:.2f}N {it['lon']:.2f}E"
    return f"{pos}・{z}" + (f"（距基線 {d:.0f} 浬）" if d is not None else "")


def vessel(m: dict) -> str:
    return f"{CAT_ZH.get(m.get('category'), m.get('category') or '')} {m.get('name') or m.get('mmsi')}".strip()


def item_lines(it: dict) -> str:
    if it["kind"] == "moving_formation":
        names = "、".join(vessel(m) for m in it["members"][:6])
        return (f"🧭 移動中的公務船編隊（{len(it['members'])} 艘）\n  {names}\n"
                f"  同行 {it['duration_hours']:.0f} 小時・位移 {it['displacement_km']:.0f} km・"
                f"航速中位數 {it['median_speed_kn']:.0f} 節\n  最新 {tw_time(it.get('last_seen'))}・{where(it)}")
    head = "➡️ 進入台灣東部／巴士海峽" if it["kind"] == "east_entry" else "🚩 進入台灣 24 浬"
    spd = f"・{it['speed']} 節" if it.get("speed") is not None else ""
    return f"{head}：{vessel(it)}（MMSI {it['mmsi']}）\n  {tw_time(it.get('time'))}{spd}・{where(it)}"


def build_message(alert: dict) -> str | None:
    items = alert.get("items") or []
    if not items:
        return None
    lines = ["🚢 中國公務船異常動態（台灣時間）"] + [item_lines(it) for it in items[:MAX_ITEMS]]
    if len(items) > MAX_ITEMS:
        lines.append(f"…另有 {len(items) - MAX_ITEMS} 則")
    lines.append(f"{COVERAGE_NOTE}\n{SITE}")
    return "\n\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--alert", default=str(ALERT))
    a = ap.parse_args(argv)
    p = Path(a.alert)
    if not p.exists():
        print("沒有 alert.json，略過")
        return 0
    text = build_message(json.loads(p.read_text(encoding="utf-8")))
    if not text:
        print("alert.json 沒有 items，略過")
        return 0
    if a.dry_run:
        print(text)
        return 0
    token, user = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN"), os.environ.get("LINE_USER_ID")
    if not (token and user):
        print("缺 LINE_CHANNEL_ACCESS_TOKEN / LINE_USER_ID")
        return 1
    import requests
    r = requests.post("https://api.line.me/v2/bot/message/push",
                      headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                      json={"to": user, "messages": [{"type": "text", "text": text[:4900]}]}, timeout=30)
    print(f"LINE 推送 {r.status_code}")
    if r.status_code != 200:
        print(r.text[:500])
    return 0 if r.status_code == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
