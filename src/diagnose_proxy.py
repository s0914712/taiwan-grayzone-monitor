#!/usr/bin/env python3
"""SOCKS5 代理連線診斷 —— 分辨「被代理商擋」與「被目的端擋」。

背景：2026-09 AIS 停擺。代理商 Byteful 客服說是「用 IP 而非主機名存取」，
改用 socks5h 後錯誤碼從 0x02（Connection not allowed by ruleset，代理自己
擋的）變成 0x05（Connection refused，代理撥出去被拒）。0x05 至少有三種成因，
光看單一結果分不出來，必須有對照組：

  控制組-主機名  socks5h + example.com  → 代理的 domain 路徑本身健康嗎？
  控制組-IP      socks5  + example.com  → 0x02 是「MPB 被列黑名單」還是
                                          「一律不准用 IP 形式連線」？
  出口 IP        socks5h + ipify        → 出口在哪一國？MPB 會擋境外 IP
  目標-主機名    socks5h + MPB :443     → 本案主體
  目標-IP        socks5  + MPB :443     → 原本的失敗方式
  目標-80 埠     socks5h + MPB :80      → 規則是不是綁 443
  DNS 基準       socks5h + 不存在的域名 → 這家代理怎麼回報解析失敗

用法：
    POOL="$(cat pool.txt)" python3 src/diagnose_proxy.py        # 預設測 3 個代理
    POOL=... python3 src/diagnose_proxy.py --proxies 5
"""
import argparse
import os
import re
import sys

import requests
import urllib3

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fetch_ais_data import MPB_URL, MPB_HEADERS, build_proxy_url, get_proxy_list

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# SOCKS5 REP 欄位（RFC 1928 §6）
# 注意 0x05：協定上是「連線被拒」，但 2026-09-17 實測 Byteful 的代理把「DNS
# 解析失敗」也回成 0x05（拿一個不存在的域名去試，回的是 0x05 而不是預期的
# 0x04）。所以在這家代理上看到 0x05，先當成「解析不出來」而不是「對方拒絕」——
# 這就是為什麼 DNS 基準那一格非跑不可。
SOCKS5_REPLY = {
    '0x01': '一般性 SOCKS 伺服器失敗',
    '0x02': '代理規則不允許（← 代理商自己擋的，黑名單）',
    '0x03': '網路無法到達',
    '0x04': '主機無法到達',
    '0x05': '連線被拒／解析失敗（Byteful 兩種都回這個，看 DNS 基準那格）',
    '0x06': 'TTL 逾時',
    '0x07': '不支援的指令',
    '0x08': '不支援的位址型別',
}

_REP_RE = re.compile(r'(0x0[0-8]):')

GENERIC_HEADERS = {'User-Agent': 'curl/8.0'}

# 出口位置查詢：走代理出去，回傳的就是該出口的國別
EXIT_URL = 'http://ip-api.com/json/?fields=status,country,regionName,query'

# (標籤, scheme, url, 說明)
PROBES = [
    ('控制組-主機名', 'socks5h', 'https://example.com', '代理 domain 路徑是否正常'),
    ('控制組-IP  ', 'socks5', 'https://example.com', '是否「一律禁止 IP 形式」'),
    ('出口位置   ', 'socks5h', EXIT_URL, '出口在哪一國（MPB 會擋境外）'),
    ('目標-主機名', 'socks5h', MPB_URL, '本案主體'),
    ('目標-IP    ', 'socks5', MPB_URL, '原本的失敗方式'),
    ('目標-80埠  ', 'socks5h', MPB_URL.replace('https://', 'http://'), '規則是否綁 443'),
    ('DNS 基準   ', 'socks5h', 'https://nx-does-not-exist-9f3a.example', '解析失敗長什麼樣'),
]


def mask_ip(ip):
    """公開 log 不印完整出口 IP（residential 出口屬於代理商資產）。"""
    parts = str(ip).split('.')
    return '.'.join(parts[:2] + ['x', 'x']) if len(parts) == 4 else '?'


# 0x04 在 Byteful 上依連線形式代表不同的事（對照後台 Status Code）：
#   socks5h（送主機名）→ 代理端解析不出這個主機名（DNS 基準那格也是 0x04）
#   socks5 （送 IP）   → 不用解析，0x04 是後台的 8213「No node found for given
#                        parameters」：沒有符合帳號參數的出口節點。2026-12-08 實測
#                        （Request 2662221b…，目標 61.57.43.122）。舊版一律標成
#                        「DNS 解析失敗」，會把節點不足誤判成解析問題。
SCHEME_REPLY = {
    ('socks5h', '0x04'): '主機無法到達（代理端解析不出這個主機名）',
    ('socks5', '0x04'): '主機無法到達（Byteful 後台 8213：找不到符合帳號參數的節點）',
}


def rep_code(exc):
    """從例外訊息撈出 SOCKS5 REP 碼（'0x04'），沒有回 None。"""
    m = _REP_RE.search(str(exc))
    return m.group(1) if m else None


def describe(exc, scheme=None):
    """把 requests 例外翻成「SOCKS REP 碼 + 中文」或原始錯誤摘要。"""
    text = str(exc)
    code = rep_code(exc)
    if code:
        label = SCHEME_REPLY.get((scheme, code)) or SOCKS5_REPLY.get(code, '未知')
        return f'{code} {label}'
    for needle, label in (('timed out', '逾時'), ('Timeout', '逾時'),
                          ('SSLError', 'TLS 失敗'), ('ProxyError', '代理錯誤')):
        if needle in text:
            return label
    return text[:90]


def probe(proxy, scheme, url, timeout):
    """回傳 (ok, REP 碼或 None, 顯示文字)。"""
    proxy_url = build_proxy_url(proxy, scheme)
    proxies = {'http': proxy_url, 'https': proxy_url}
    headers = MPB_HEADERS if 'motcmpb' in url else GENERIC_HEADERS
    try:
        r = requests.get(url, headers=headers, proxies=proxies,
                         timeout=timeout, verify=False)
        if url == EXIT_URL:
            try:
                d = r.json()
                return True, None, (f'✅ {d.get("country", "?")} / {d.get("regionName", "?")}'
                                    f'（出口 {mask_ip(d.get("query"))}）')
            except ValueError:
                pass
        body = r.text[:60].replace('\n', ' ') if len(r.content) < 400 else ''
        return True, None, f'✅ HTTP {r.status_code} · {len(r.content):,}B {body}'
    except requests.RequestException as e:
        return False, rep_code(e), f'❌ {describe(e, scheme)}'


def verdict(results):
    """依實際探測結果下結論（純函式）。

    results: [{label: (ok, code), ...}, ...]，每個代理一個 dict，key 是去掉空白的標籤。
    舊版這裡印的是一張固定的對照表，連「控制組-主機名 ✅」這種當輪根本沒發生的
    結果都照印，看 log 的人很容易誤讀。
    """
    if not results:
        return ['沒有可診斷的代理']

    def all_(label, pred):
        vals = [r[label] for r in results if label in r]
        return bool(vals) and all(pred(v) for v in vals)

    def any_ok(label):
        return any(r.get(label, (False, None))[0] for r in results)

    lines = []
    control_dead = all_('控制組-主機名', lambda v: not v[0]) and all_('控制組-IP', lambda v: not v[0])
    if any_ok('目標-IP') or any_ok('目標-主機名'):
        ok = [k for k in ('目標-IP', '目標-主機名') if any_ok(k)]
        lines.append(f'✅ 有出口抓得到 AIS（{"、".join(ok)}）—— 代理可用，'
                     '抓取失敗多半是抽到被擋的出口')
    elif control_dead:
        lines.append('🔴 連控制組 example.com 都不通 → 代理商整體不可用，不是航港局擋我們')
        if all_('控制組-IP', lambda v: v[1] == '0x04') or all_('目標-IP', lambda v: v[1] == '0x04'):
            lines.append('   IP 形式回 0x04 = Byteful 後台 8213「No node found for given '
                         'parameters」：沒有符合帳號參數的節點 → 檢查 POOL 使用者名稱的參數'
                         '（國家／城市／ISP／session），或聯絡 Byteful')
        if all_('控制組-主機名', lambda v: v[1] == '0x02'):
            lines.append('   主機名形式連 example.com 也回 0x02 → 代理商規則層也在擋')
    else:
        if any_ok('控制組-主機名') and not any_ok('目標-主機名'):
            lines.append('🟠 控制組主機名通、MPB 主機名不通 → MPB 這條路徑被擋或解析不出')
        if any_ok('控制組-IP') and not any_ok('目標-IP'):
            lines.append('🟠 控制組 IP 形式通、MPB IP 形式不通 → MPB 的 IP 被擋或出口連不到')
    dns = [r.get('DNS 基準', (None, None))[1] for r in results]
    tgt = [r.get('目標-主機名', (None, None))[1] for r in results]
    if any(dns) and dns == tgt:
        lines.append(f'   目標-主機名 與 DNS 基準同碼（{dns[0]}）→ 代理端解析不出 '
                     'mpbais.motcmpb.gov.tw，主機名形式（socks5h）不可用')
    if not lines:
        lines.append('結果混雜，請逐格對照上方')
    return lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--proxies', type=int, default=3, help='測幾個代理（預設 3）')
    ap.add_argument('--timeout', type=int, default=20)
    ap.add_argument('--show-host', action='store_true',
                    help='印出代理 host（本機用；公開的 Actions log 不要開）')
    args = ap.parse_args()

    pool = get_proxy_list()
    if not pool:
        return 1

    print(f'\n共 {len(pool)} 個代理，取前 {args.proxies} 個診斷'
          f'（逐項 timeout {args.timeout}s）')
    results = []
    for p in pool[:args.proxies]:
        who = f'{p["host"]}:{p["port"]}' if args.show_host else f'port {p["port"]}'
        print(f'\n{"="*72}\n代理 {who}\n{"="*72}')
        row = {}
        for label, scheme, url, why in PROBES:
            ok, code, text = probe(p, scheme, url, args.timeout)
            row[label.strip()] = (ok, code)
            print(f'  {label} {text}')
            print(f'             ↳ {why}')
        results.append(row)

    print(f'\n{"="*72}\n判讀\n{"="*72}')
    for line in verdict(results):
        print(f'  {line}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
