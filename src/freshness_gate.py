#!/usr/bin/env python3
"""Freshness gate — 本機管線為主、Actions 為備援時，決定這一輪 workflow 要不要跑。

本機（台灣 IP，直連港務局 AIS 不需代理）每 30-60 分鐘產生並 push 資料；
只要 repo 裡的輸出檔夠新，Actions 這一輪就跳過，避免與本機重複寫入 / 互相 rebase、
也省下代理流量。本機停機（檔案變舊）時 Actions 自動接手。

用法（workflow 的 gate job）：
    python src/freshness_gate.py --file data/ais_snapshot.json --max-age-hours 3
    → 寫 `skip=true|false` 到 $GITHUB_OUTPUT；workflow_dispatch（手動觸發）永遠不跳過。

只用 stdlib；檔案缺失 / 無法解析 → 不跳過（寧可重跑也不要漏跑）。
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone


def age_hours(path, field='updated_at', now=None):
    """回傳檔案內 updated_at 距今小時數；讀不到回傳 None。"""
    try:
        with open(path, encoding='utf-8') as f:
            ts = json.load(f).get(field)
        dt = datetime.fromisoformat(str(ts).replace('Z', '+00:00'))
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return (now - dt).total_seconds() / 3600


def decide(ages, max_age_hours, event_name):
    """全部檔案都夠新才跳過；手動觸發一律執行。"""
    if event_name == 'workflow_dispatch':
        return False, 'manual dispatch — always run'
    if not ages or any(a is None for a in ages.values()):
        return False, f'unreadable/missing: {ages}'
    stale = {p: round(a, 2) for p, a in ages.items() if a > max_age_hours}
    if stale:
        return False, f'stale (> {max_age_hours}h): {stale}'
    return True, f'fresh (<= {max_age_hours}h): ' + ', '.join(f'{p}={a:.2f}h' for p, a in ages.items())


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--file', action='append', required=True)
    ap.add_argument('--max-age-hours', type=float, required=True)
    a = ap.parse_args(argv)
    ages = {p: age_hours(p) for p in a.file}
    skip, why = decide(ages, a.max_age_hours, os.environ.get('GITHUB_EVENT_NAME', ''))
    print(f"freshness gate: skip={str(skip).lower()} — {why}")
    out = os.environ.get('GITHUB_OUTPUT')
    if out:
        with open(out, 'a', encoding='utf-8') as f:
            f.write(f"skip={str(skip).lower()}\n")
    return 0


if __name__ == '__main__':
    sys.exit(main())
