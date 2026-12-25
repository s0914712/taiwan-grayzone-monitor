#!/usr/bin/env python3
"""NS-CMIC 監控的即時 LINE 通知（`cmic-line-notify.yml`，`docs/cmic/alert.json` 被 push 時觸發）。

alert.json 由 `cmic_monitor.py` 只在有新警示時改寫：連結到 OFAC NS-CMIC 集團的船進入台灣 24 浬、
在海纜 5km 內低速逗留，或名單本身有新增／移除。一次 push 推一則文字訊息。
只用 requests 直接 POST（不 import SendMessage，避免拉進 matplotlib）。`--dry-run` 只印。
"""
import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALERT = ROOT / "docs" / "cmic" / "alert.json"
DATA_URL = "https://github.com/s0914712/taiwan-grayzone-monitor/blob/main/data/cmic_vessels.json"
ZONE_ZH = {"internal_waters": "內水", "territorial_sea": "領海 12 浬內", "contiguous_zone": "鄰接區 24 浬內",
           "eez": "經濟海域", "high_seas": "公海", "unknown": "未知海域"}
CONF_ZH = {"high": "高信度", "medium": "中信度"}
MAX_ITEMS = 8


def item_line(it: dict) -> str:
    if it["kind"] == "ofac_change":
        add = "、".join(a["name"] for a in it.get("added") or []) or "無"
        rem = "、".join(a["name"] for a in it.get("removed") or []) or "無"
        return f"📋 OFAC NS-CMIC 名單異動（{it.get('date')}）\n  新增：{add}\n  移除：{rem}"
    where = ZONE_ZH.get(it.get("zone"), it.get("zone"))
    if it.get("distance_to_baseline_nm") is not None:
        where += f"（距基線 {it['distance_to_baseline_nm']} 浬）"
    head = "🚩 進入台灣 24 浬" if it["kind"] == "zone" else "🔌 海纜旁低速"
    parts = [f"{head}：{it.get('name') or it['mmsi']}（MMSI {it['mmsi']}）",
             f"  集團 {it.get('group')}・{CONF_ZH.get(it.get('confidence'), it.get('confidence'))}",
             f"  {where}；距海纜 {it.get('nearest_cable_km')} km；{it.get('speed')} 節",
             f"  位置 {it.get('lat')}, {it.get('lon')}"]
    if it.get("evidence"):
        parts.append(f"  依據：{it['evidence'][0]}")
    return "\n".join(parts)


def build_message(alert: dict) -> str | None:
    items = alert.get("items") or []
    if not items:
        return None
    lines = ["⚠️ 中國軍工企業（OFAC NS-CMIC）關聯船隻動態"]
    lines += [item_line(it) for it in items[:MAX_ITEMS]]
    if len(items) > MAX_ITEMS:
        lines.append(f"…另有 {len(items) - MAX_ITEMS} 則")
    lines.append(f"NS-CMIC 是美國的投資禁令，不是制裁；船隊連結為研判線索。\n{DATA_URL}")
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
