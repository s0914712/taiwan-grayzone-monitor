"""SOCKS5 代理 scheme 選擇（src/fetch_ais_data.py）。

2026-09 事件：AIS 端點被代理商 Byteful 擋掉十天，客服回覆「you are accessing
it via the IP address rather than the hostname」。requests 的 socks5:// 會在
**本機**解析 DNS，代理只看得到 IP，主機名白名單因此比不到。修法是預設改用
socks5h://（由代理端解析），socks5 只留後備。
"""
import fetch_ais_data as f


def _p(port, host='proxy.example.net'):
    return {'host': host, 'port': port, 'user': 'u', 'pass': 'pw'}


# ── build_proxy_url ────────────────────────────────────────────────────────

def test_default_scheme_is_socks5h():
    assert f.PROXY_SCHEMES[0] == 'socks5h'
    assert f.build_proxy_url(_p(1080)) == 'socks5h://u:pw@proxy.example.net:1080'


def test_explicit_scheme_is_honoured():
    assert f.build_proxy_url(_p(1080), 'socks5').startswith('socks5://')


# ── build_proxy_attempts ───────────────────────────────────────────────────

def test_schemes_interleave_per_proxy():
    """兩種 scheme 交錯：同一個代理先試完所有 scheme 才換下一個。

    2026-09-17 的教訓：分段式（先掃完 socks5h 再退回 socks5）把當下唯一能通的
    socks5 排到第 31 順位，前 30 次全浪費。
    """
    pool = [_p(1000), _p(1001)]
    attempts = f.build_proxy_attempts(pool, ('socks5h', 'socks5'), max_attempts=4)
    assert attempts == [
        (pool[0], 'socks5h'), (pool[0], 'socks5'),
        (pool[1], 'socks5h'), (pool[1], 'socks5'),
    ]


def test_both_schemes_covered_within_first_two_attempts():
    pool = [_p(1000 + i) for i in range(50)]
    assert {s for _, s in f.build_proxy_attempts(pool)[:2]} == set(f.PROXY_SCHEMES)


def test_total_attempts_are_bounded():
    pool = [_p(1000 + i) for i in range(50)]
    assert len(f.build_proxy_attempts(pool)) == f.MAX_PROXY_ATTEMPTS


def test_odd_cap_truncates_mid_proxy():
    pool = [_p(1000), _p(1001)]
    attempts = f.build_proxy_attempts(pool, ('socks5h', 'socks5'), max_attempts=3)
    assert len(attempts) == 3 and attempts[-1] == (pool[1], 'socks5h')


def test_single_scheme_stays_single():
    pool = [_p(1000), _p(1001)]
    attempts = f.build_proxy_attempts(pool, ('socks5h',))
    assert {s for _, s in attempts} == {'socks5h'} and len(attempts) == 2


def test_empty_pool_yields_no_attempts():
    assert f.build_proxy_attempts([]) == []


# ── get_proxy_schemes（PROXY_SCHEME 覆寫） ─────────────────────────────────

def test_env_override(monkeypatch):
    monkeypatch.setenv('PROXY_SCHEME', 'socks5')
    assert f.get_proxy_schemes() == ('socks5',)


def test_env_override_accepts_list(monkeypatch):
    monkeypatch.setenv('PROXY_SCHEME', ' socks5h , socks5 ')
    assert f.get_proxy_schemes() == ('socks5h', 'socks5')


def test_blank_env_falls_back_to_default(monkeypatch):
    monkeypatch.setenv('PROXY_SCHEME', '   ')
    assert f.get_proxy_schemes() == f.PROXY_SCHEMES


# ── diagnose_proxy.describe：把 SOCKS5 REP 碼從例外訊息裡撈出來 ────────────
# 樣本是 2026-09-17 update-ais.yml 實際 log 的原字串。

def _err(msg):
    return Exception(
        "SOCKSHTTPSConnectionPool(host='mpbais.motcmpb.gov.tw', port=443): Max "
        "retries exceeded with url: /aismpb/tools/geojsonais.ashx (Caused by "
        f'NewConnectionError("SOCKSHTTPSConnection(host=\'mpbais.motcmpb.gov.tw\', '
        f'port=443): Failed to establish a new connection: {msg}"))')


def test_describe_ruleset_block_is_labelled_as_provider_side():
    from diagnose_proxy import describe
    out = describe(_err('0x02: Connection not allowed by ruleset'))
    assert out.startswith('0x02') and '代理商自己擋' in out


def test_describe_refused_is_ambiguous_on_byteful():
    """0x05 在這家代理上同時代表「對方拒絕」與「DNS 解析失敗」。

    實測：拿不存在的域名去解析，回的是 0x05 而不是標準的 0x04，所以說明文字
    不能寫死成「對方拒絕」——那會讓人把 DNS 問題誤判成上游拒絕（本案就發生過）。
    """
    from diagnose_proxy import describe
    out = describe(_err('0x05: Connection refused'))
    assert out.startswith('0x05') and '解析失敗' in out


def test_describe_0x04_depends_on_scheme():
    """0x04：送主機名 = 代理端解析不出；送 IP = Byteful 8213 找不到節點（2026-12-08 實測）。

    舊版一律標「DNS 解析失敗」，可是送 IP 根本不用解析 —— 把節點不足誤判成 DNS。
    """
    from diagnose_proxy import describe
    hostname = describe(_err('0x04: Host unreachable'), 'socks5h')
    ip_form = describe(_err('0x04: Host unreachable'), 'socks5')
    assert hostname.startswith('0x04') and '解析' in hostname
    assert ip_form.startswith('0x04') and '8213' in ip_form and '解析' not in ip_form
    # 不知道 scheme 時不下結論
    assert '解析' not in describe(_err('0x04: Host unreachable'))


def test_verdict_whole_provider_down_points_at_8213():
    """2026-12-08 run 47976425152：三個出口每一格都一樣。"""
    from diagnose_proxy import verdict
    row = {'控制組-主機名': (False, '0x02'), '控制組-IP': (False, '0x04'),
           '出口位置': (False, '0x02'), '目標-主機名': (False, '0x04'),
           '目標-IP': (False, '0x04'), '目標-80埠': (False, '0x02'),
           'DNS 基準': (False, '0x04')}
    text = '\n'.join(verdict([row, row, row]))
    assert 'example.com 都不通' in text and '8213' in text
    assert '有出口抓得到' not in text


def test_verdict_some_exit_reaches_mpb():
    """2026-11-30 run 46331020246：8386 全擋、8502/8769 IP 形式 200。"""
    from diagnose_proxy import verdict
    blocked = {'控制組-主機名': (False, '0x02'), '控制組-IP': (False, '0x02'),
               '目標-主機名': (False, '0x04'), '目標-IP': (False, '0x02'),
               'DNS 基準': (False, '0x04')}
    works = dict(blocked, **{'目標-IP': (True, None), '控制組-IP': (True, None)})
    text = '\n'.join(verdict([blocked, works, works]))
    assert '有出口抓得到 AIS（目標-IP）' in text
    assert 'example.com 都不通' not in text
    assert '解析不出' in text      # 目標-主機名 與 DNS 基準同為 0x04


def test_verdict_mpb_path_blocked_but_provider_fine():
    from diagnose_proxy import verdict
    row = {'控制組-主機名': (True, None), '控制組-IP': (True, None),
           '目標-主機名': (False, '0x02'), '目標-IP': (False, '0x02'),
           'DNS 基準': (False, '0x04')}
    text = '\n'.join(verdict([row]))
    assert 'MPB 主機名不通' in text and 'MPB IP 形式不通' in text


def test_verdict_empty():
    from diagnose_proxy import verdict
    assert verdict([]) == ['沒有可診斷的代理']


def test_describe_timeout_without_rep_code():
    from diagnose_proxy import describe
    assert describe(Exception('HTTPSConnectionPool: Read timed out.')) == '逾時'


# ── fetch_via_proxies：socks5h 撞到代理端 DNS 失敗就停用 ─────────────────
#
# 2026-11-30 proxy-diagnose：三個出口的 socks5h 全部 0x04（連不存在的網域也
# 0x04 → 代理端 resolver 解析不出 MPB），同一輪 socks5（IP 形式）8386 回 0x02、
# 8502/8769 回 200 + 3.4MB。前一天 13:16 的 AIS 抓取 12 次裡有 6 次浪費在必敗的
# socks5h 上，剩下 6 次 IP 形式剛好都抽到被擋的出口。

class _Resp:
    status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return {'features': [1, 2, 3]}


def _socks_error(code):
    import requests
    return requests.exceptions.ConnectionError(
        "SOCKSHTTPSConnectionPool(host='mpbais.motcmpb.gov.tw', port=443): "
        f'Failed to establish a new connection: {code}')


def _fake_get(outcomes, calls):
    """outcomes: {(port, scheme): REP code 或 'ok'}；未列出的一律 0x02。"""
    def get(url, proxies=None, **kw):
        scheme = proxies['https'].split('://', 1)[0]
        port = int(proxies['https'].rsplit(':', 1)[1])
        calls.append((port, scheme))
        result = outcomes.get((port, scheme), '0x02: Connection not allowed by ruleset')
        if result == 'ok':
            return _Resp()
        raise _socks_error(result)
    return get


def test_resolver_failure_detection():
    assert f.is_proxy_resolver_failure('socks5h', 'x 0x04: Host unreachable')
    assert f.is_proxy_resolver_failure('socks5h', 'x 0x05: Connection refused')
    assert not f.is_proxy_resolver_failure('socks5h', 'x 0x02: not allowed by ruleset')
    # IP 形式的 0x04/0x05 是出口到 MPB 不通 —— 逐出口，不代表整個 scheme 死掉
    assert not f.is_proxy_resolver_failure('socks5', 'x 0x04: Host unreachable')
    assert not f.is_proxy_resolver_failure('socks5h', None)


def test_socks5h_resolver_failure_gives_remaining_attempts_to_ip_form():
    pool = [_p(8000 + i) for i in range(10)]
    calls = []
    outcomes = {(8000 + i, 'socks5h'): '0x04: Host unreachable' for i in range(10)}
    outcomes[(8007, 'socks5')] = 'ok'
    resp, data, made, err, dead = f.fetch_via_proxies(
        pool, ('socks5h', 'socks5'), max_attempts=12, get=_fake_get(outcomes, calls))
    assert data == {'features': [1, 2, 3]} and err is None
    assert dead == {'socks5h'}
    # socks5h 只試第一次；之後每一次都是 IP 形式，第 8 個出口成功
    assert calls[0] == (8000, 'socks5h')
    assert [s for _, s in calls[1:]] == ['socks5'] * 8
    assert calls[-1] == (8007, 'socks5') and made == 9


def test_old_interleaving_would_have_missed_the_working_exit():
    """同一組結果，舊的固定交錯在 12 次內輪不到第 8 個出口的 IP 形式。"""
    pool = [_p(8000 + i) for i in range(10)]
    assert (pool[7], 'socks5') not in f.build_proxy_attempts(
        pool, ('socks5h', 'socks5'), max_attempts=12)


def test_ruleset_block_on_socks5h_does_not_disable_it():
    """0x02 是規則擋，可能逐出口不同，不停用。"""
    pool = [_p(8000), _p(8001)]
    calls = []
    outcomes = {(8001, 'socks5h'): 'ok'}
    _, data, _, _, dead = f.fetch_via_proxies(
        pool, ('socks5h', 'socks5'), max_attempts=12, get=_fake_get(outcomes, calls))
    assert data is not None and dead == set()
    assert calls == [(8000, 'socks5h'), (8000, 'socks5'), (8001, 'socks5h')]


def test_single_scheme_is_never_disabled():
    pool = [_p(8000), _p(8001)]
    calls = []
    outcomes = {(8000, 'socks5h'): '0x04: Host unreachable',
                (8001, 'socks5h'): '0x04: Host unreachable'}
    _, data, made, err, dead = f.fetch_via_proxies(
        pool, ('socks5h',), max_attempts=12, get=_fake_get(outcomes, calls))
    assert data is None and made == 2 and dead == set() and '0x04' in err


def test_all_fail_is_bounded_and_reports_last_error():
    pool = [_p(8000 + i) for i in range(50)]
    calls = []
    outcomes = {(8000 + i, 'socks5h'): '0x04: Host unreachable' for i in range(50)}
    _, data, made, err, dead = f.fetch_via_proxies(
        pool, ('socks5h', 'socks5'), get=_fake_get(outcomes, calls))
    assert data is None and made == f.MAX_PROXY_ATTEMPTS == len(calls)
    assert '0x02' in err and dead == {'socks5h'}
    # 不重複打同一個 (出口, scheme)
    assert len(set(calls)) == len(calls)


def test_non_json_body_is_a_failure_not_a_crash():
    import requests

    class _Html(_Resp):
        def json(self):
            raise requests.exceptions.JSONDecodeError('Expecting value', '<html>', 0)

    pool = [_p(8000), _p(8001)]
    seq = iter([_Html(), _Resp()])
    _, data, made, _, _ = f.fetch_via_proxies(
        pool, ('socks5',), max_attempts=4, get=lambda *a, **kw: next(seq))
    assert data == {'features': [1, 2, 3]} and made == 2


# ── 優先使用上次成功的出口（data/proxy_preference.json） ──────────────────
#
# 2026-12-02 12:00 port 8725 用 IP 形式成功。出口會隨時間變（8502 在 11-30 通、
# 12-02 不通），所以是「排第一」而不是「只用它」。

def test_preference_moves_port_and_scheme_to_front():
    pool = [_p(8001), _p(8725), _p(8003)]
    ordered, schemes = f.apply_proxy_preference(
        pool, ('socks5h', 'socks5'), {'port': 8725, 'scheme': 'socks5'})
    assert [p['port'] for p in ordered] == [8725, 8001, 8003]
    assert schemes == ('socks5', 'socks5h')
    # 第一次嘗試就是上次成功的組合
    assert f.build_proxy_attempts(ordered, schemes)[0] == (pool[1], 'socks5')


def test_preference_missing_port_keeps_rotation():
    pool = [_p(8001), _p(8002)]
    ordered, schemes = f.apply_proxy_preference(
        pool, ('socks5h', 'socks5'), {'port': 9999, 'scheme': None})
    assert ordered == pool and schemes == ('socks5h', 'socks5')
    assert f.apply_proxy_preference(pool, ('socks5h',), None) == (pool, ('socks5h',))


def test_preferred_exit_failing_falls_through_to_others():
    pool = [_p(8001), _p(8725), _p(8003)]
    ordered, schemes = f.apply_proxy_preference(
        pool, ('socks5h', 'socks5'), {'port': 8725, 'scheme': 'socks5'})
    calls, won = [], []
    outcomes = {(8725, 'socks5'): '0x04: Host unreachable',
                (8725, 'socks5h'): '0x04: Host unreachable',
                (8003, 'socks5'): 'ok'}
    _, data, _, _, _ = f.fetch_via_proxies(
        ordered, schemes, max_attempts=16, get=_fake_get(outcomes, calls),
        on_success=lambda p, s: won.append((p['port'], s)))
    assert data is not None and won == [(8003, 'socks5')]
    assert calls[0] == (8725, 'socks5')


def test_save_and_load_preference_roundtrip(tmp_path, monkeypatch):
    monkeypatch.delenv('PROXY_PREFER_PORT', raising=False)
    path = tmp_path / 'pref.json'
    assert f.load_proxy_preference(str(path)) is None
    assert f.save_proxy_preference(_p(8725), 'socks5', path=str(path)) is True
    assert f.load_proxy_preference(str(path)) == {'port': 8725, 'scheme': 'socks5'}
    # 同一組合不重寫（避免每輪產生 git diff）
    assert f.save_proxy_preference(_p(8725), 'socks5', path=str(path)) is False
    # 檔案不含代理 host／帳密（repo 是公開的）
    text = path.read_text()
    assert 'proxy.example.net' not in text and 'pw' not in text


def test_env_override_beats_file(tmp_path, monkeypatch):
    path = tmp_path / 'pref.json'
    f.save_proxy_preference(_p(8725), 'socks5', path=str(path))
    monkeypatch.setenv('PROXY_PREFER_PORT', '8100')
    assert f.load_proxy_preference(str(path)) == {'port': 8100, 'scheme': None}


def test_success_callback_error_does_not_discard_data():
    pool = [_p(8001)]

    def boom(p, s):
        raise OSError('disk full')

    _, data, _, err, _ = f.fetch_via_proxies(
        pool, ('socks5',), get=_fake_get({(8001, 'socks5'): 'ok'}, []), on_success=boom)
    assert data is not None and err is None


def test_committed_preference_file_is_valid(monkeypatch):
    monkeypatch.delenv('PROXY_PREFER_PORT', raising=False)
    pref = f.load_proxy_preference()
    assert pref is None or (isinstance(pref['port'], int)
                            and pref['scheme'] in ('socks5', 'socks5h', None))
