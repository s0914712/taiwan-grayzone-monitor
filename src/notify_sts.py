"""旁靠衛星取證的即時 LINE 通知（`sts-line-notify.yml`，push 觸發）

本機管線（localpipe/sts_chips.py）在「旁靠進行中剛好有衛星拍到、且影像上看到目標」時，
把切片 JPEG 與 `docs/sts_chips/alert.json` 一起 push 到 main；只有出現新發現才會改寫這個檔，
workflow 以 `paths` 觸發，所以一次 push 最多一則通知。

alert.json：
  {"alert_id": "...", "created_at": "...", "findings": [
     {"sensor": "optical"|"sar", "date", "acquired", "lat", "lon", "classification",
      "risk_score", "duration_hours", "vessels": [{"mmsi","name","type_name"}, ...],
      "length_m", "peak_ratio", "reason", "img": "<檔名>.jpg"}]}

圖片 URL 用本次 commit 的 raw.githubusercontent（不可變，LINE 快取不會拿到別張圖）。
`--dry-run` 只印訊息。
"""

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALERT = ROOT / 'docs' / 'sts_chips' / 'alert.json'
SENSOR = {'optical': '光學 Sentinel-2', 'sar': '雷達 Sentinel-1'}
CLASS = {'suspicious': '可疑', 'normal': '一般', 'pair_trawling': '雙拖'}
PAGE = 'https://s0914712.github.io/taiwan-grayzone-monitor/ship-transfers.html'
MAX_IMAGES = 4


def finding_line(i, f):
    names = ' ／ '.join((v.get('name') or v.get('mmsi') or '?').strip() for v in f.get('vessels') or [])
    cls = CLASS.get(f.get('classification'), f.get('classification') or '')
    score = f" {f['risk_score']} 分" if f.get('risk_score') is not None else ''
    lines = [f"{i}. {names}",
             f"   {SENSOR.get(f.get('sensor'), f.get('sensor'))} {f.get('acquired') or f.get('date')} UTC",
             f"   {f.get('lat'):.4f}N {f.get('lon'):.4f}E · {cls}{score} · AIS 旁靠 {f.get('duration_hours')} 小時"]
    if f.get('length_m'):
        lines.append(f"   影像目標 ~{f['length_m']} m（峰值 {f.get('peak_ratio')}×）")
    if f.get('reason'):
        lines.append(f"   {f['reason']}")
    return '\n'.join(lines)


def build_messages(alert, repo, sha):
    fs = alert.get('findings') or []
    if not fs:
        return []
    text = '\n\n'.join([f"🛰️ 旁靠衛星取證：{len(fs)} 筆新發現"] +
                       [finding_line(i + 1, f) for i, f in enumerate(fs)] +
                       ['衛星只證明成像當下該處有目標；兩船身分以 AIS 為準，屬研判線索。', PAGE])
    msgs = [{'type': 'text', 'text': text[:4900]}]
    for f in fs[:MAX_IMAGES]:
        if f.get('img'):
            url = f"https://raw.githubusercontent.com/{repo}/{sha}/docs/sts_chips/{f['img']}"
            msgs.append({'type': 'image', 'originalContentUrl': url, 'previewImageUrl': url})
    return msgs


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--alert', default=str(ALERT))
    a = ap.parse_args(argv)
    p = Path(a.alert)
    if not p.exists():
        print('沒有 alert.json，略過')
        return 0
    alert = json.loads(p.read_text(encoding='utf-8'))
    msgs = build_messages(alert, os.environ.get('GITHUB_REPOSITORY', 's0914712/taiwan-grayzone-monitor'),
                          os.environ.get('GITHUB_SHA', 'main'))
    if not msgs:
        print('alert.json 沒有 findings，略過')
        return 0
    if a.dry_run:
        print(json.dumps(msgs, ensure_ascii=False, indent=1))
        return 0
    token = os.environ.get('LINE_CHANNEL_ACCESS_TOKEN')
    user = os.environ.get('LINE_USER_ID')
    if not (token and user):
        print('缺 LINE_CHANNEL_ACCESS_TOKEN / LINE_USER_ID')
        return 1
    # 不 import SendMessage：它連帶載入 publish_threads／matplotlib 等，這裡只需要一次 POST
    import requests
    r = requests.post('https://api.line.me/v2/bot/message/push',
                      headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
                      json={'to': user, 'messages': msgs[:5]}, timeout=30)
    print(f'LINE 推送 {r.status_code}（{len(msgs)} 則）')
    if r.status_code != 200:
        print(r.text[:500])
    return 0 if r.status_code == 200 else 1


if __name__ == '__main__':
    sys.exit(main())
