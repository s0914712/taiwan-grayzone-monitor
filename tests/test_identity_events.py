"""身分變更事件的信標過濾（fetch_ais_data.is_beacon_identity_event）。

5,000 筆上限曾經 96.6% 是漁網信標電量 % 跳動，檔案只涵蓋 4.75 小時，
評分的「近 7 天身分變更」與 tier-2 的身分變更船收錄都因此失真。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

import fetch_ais_data as F  # noqa: E402


def _ev(mmsi, old, new, field='name'):
    return {'mmsi': mmsi, 'timestamp': '2026-12-20T19:15:06+00:00',
            'changes': [{'field': field, 'old': old, 'new': new}]}


def test_buoy_battery_percent_change_is_beacon():
    assert F.is_beacon_identity_event(
        _ev('994160448', 'BUOY43146-03-76%', 'BUOY43146-03-75%'))


def test_net_beacon_percent_on_valid_looking_mmsi_is_beacon():
    assert F.is_beacon_identity_event(_ev('412000001', 'MINQUANYU06609 80%', 'MINQUANYU06609 79%'))


def test_voltage_suffix_beacon_is_beacon():
    assert F.is_beacon_identity_event(_ev('412000002', 'NET 12.5V', 'NET 12.4V'))


def test_real_vessel_rename_is_kept():
    assert not F.is_beacon_identity_event(_ev('413123456', 'HAI XING 8', 'DA SHENG'))


def test_real_vessel_callsign_change_is_kept():
    assert not F.is_beacon_identity_event(_ev('413123456', 'BXAB1', 'BXAB2', field='call_sign'))


def test_invalid_mmsi_only_is_kept_for_alias_check():
    """MID 400 未指配的假身分（閩福鼎漁07902 → 400449914）不是信標，要留給同名分身檢查。"""
    assert not F.is_beacon_identity_event(_ev('400449914', 'MINFUDINGYU07902', 'MINFUDINGYU07903'))
