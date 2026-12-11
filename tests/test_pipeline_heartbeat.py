"""Tests for src/pipeline_heartbeat.py — data-pipeline 心跳的派發規則。"""
import json
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

import pipeline_heartbeat as hb


@pytest.fixture(autouse=True)
def no_local_data_files(monkeypatch):
    """main() 會讀 repo 裡實際的 data/ais_snapshot.json；測試不能隨它的新舊變動結果。"""
    monkeypatch.setattr(hb, 'DATA_FRESHNESS', {})


def workflow_states(**overrides):
    return json.dumps([
        {'path': f'.github/workflows/{wf}', 'state': overrides.get(wf, 'active')}
        for wf in hb.GROUP_WORKFLOWS
    ])


def at(h, m=0):
    return datetime(2026, 10, 19, h, m, tzinfo=timezone.utc)


def run(t, status='completed', conclusion='success'):
    return {'createdAt': t.isoformat().replace('+00:00', 'Z'),
            'status': status, 'conclusion': conclusion}


def runs(ais_ago=None, radar_ago=None, data=(), now=at(3)):
    out = {'update-ais.yml': [], 'cloudflare-radar.yml': [], 'update-data.yml': list(data)}
    if ais_ago is not None:
        out['update-ais.yml'].append(run(now - timedelta(minutes=ais_ago)))
    if radar_ago is not None:
        out['cloudflare-radar.yml'].append(run(now - timedelta(minutes=radar_ago)))
    return out


def test_nothing_due():
    chosen, _ = hb.plan_dispatch(at(3), runs(ais_ago=20, radar_ago=30))
    assert chosen == []


def test_ais_daytime_hourly_night_two_hourly():
    assert hb.plan_dispatch(at(3), runs(ais_ago=55, radar_ago=10))[0] == ['update-ais.yml']
    night = at(15)
    assert hb.plan_dispatch(night, runs(ais_ago=80, radar_ago=10, now=night))[0] == []
    assert hb.plan_dispatch(night, runs(ais_ago=115, radar_ago=10, now=night))[0] == ['update-ais.yml']


def test_idle_group_dispatches_both_most_overdue_first():
    chosen, _ = hb.plan_dispatch(at(3), runs(ais_ago=60, radar_ago=300))
    assert chosen == ['cloudflare-radar.yml', 'update-ais.yml']   # 300/110 > 60/50


def test_busy_group_dispatches_only_one():
    data = [run(at(3) - timedelta(minutes=2), status='in_progress', conclusion=None)]
    chosen, _ = hb.plan_dispatch(at(3), runs(ais_ago=60, radar_ago=300, data=data))
    assert chosen == ['cloudflare-radar.yml']


def test_never_dispatch_when_something_is_waiting():
    """群組只保留一個等待者，新的會把舊的擠掉 —— 排隊中的 update-data 絕不能被擠掉。"""
    data = [run(at(3) - timedelta(minutes=1), status='queued', conclusion=None)]
    chosen, reasons = hb.plan_dispatch(at(3), runs(ais_ago=500, radar_ago=500, data=data))
    assert chosen == [] and '等待中' in reasons[0]


def test_cancelled_runs_do_not_count_as_executed():
    now = at(3)
    r = runs(radar_ago=10, now=now)
    r['update-ais.yml'] = [run(now - timedelta(minutes=5), conclusion='cancelled'),
                           run(now - timedelta(minutes=90))]
    assert hb.plan_dispatch(now, r)[0] == ['update-ais.yml']


def test_running_ais_is_not_redispatched():
    now = at(3)
    r = runs(radar_ago=10, now=now)
    r['update-ais.yml'] = [run(now - timedelta(minutes=3), status='in_progress', conclusion=None),
                           run(now - timedelta(minutes=200))]
    assert hb.plan_dispatch(now, r)[0] == []


def test_no_history_counts_as_overdue():
    assert 'update-ais.yml' in hb.plan_dispatch(at(3), runs(radar_ago=10))[0]


def test_healthy_github_keeps_original_cadence():
    """心跳每次都觸發成功時，AIS 一天約 17 次（原排程：白天每小時 9 次 + 夜間每 2h 8 次）。"""
    t = at(0, 7) - timedelta(days=1)
    history = {'update-ais.yml': [], 'cloudflare-radar.yml': [], 'update-data.yml': []}
    counts = {'update-ais.yml': 0, 'cloudflare-radar.yml': 0}
    for _ in range(72):
        for wf in hb.plan_dispatch(t, history)[0]:
            history[wf] = [run(t)]
            counts[wf] += 1
        t += timedelta(minutes=20)
    assert 15 <= counts['update-ais.yml'] <= 19
    assert 10 <= counts['cloudflare-radar.yml'] <= 13      # 原排程每 2h = 12


def test_main_does_not_dispatch_when_query_fails(monkeypatch, capsys):
    calls = []

    def boom(*args):
        calls.append(args)
        raise subprocess.CalledProcessError(1, 'gh', stderr='HTTP 403')
    monkeypatch.setattr(hb, 'gh', boom)
    assert hb.main(['--ref', 'main']) == 1
    assert all(a[0] == 'run' and a[1] == 'list' for a in calls)   # 沒有呼叫 workflow run


def test_main_dispatches_due_workflows(monkeypatch):
    sent = []

    def fake_gh(*args):
        if args[:2] == ('workflow', 'list'):
            return workflow_states()
        if args[:2] == ('run', 'list'):
            return '[]'
        sent.append(args)
        return ''
    monkeypatch.setattr(hb, 'gh', fake_gh)
    assert hb.main(['--ref', 'main']) == 0
    assert sorted(a[2] for a in sent) == ['cloudflare-radar.yml', 'update-ais.yml']
    assert all(a[:2] == ('workflow', 'run') and a[-2:] == ('--ref', 'main') for a in sent)


def test_dry_run_sends_nothing(monkeypatch):
    sent = []

    def fake_gh(*args):
        if args[:2] == ('workflow', 'list'):
            return workflow_states()
        if args[:2] == ('run', 'list'):
            return '[]'
        sent.append(args)
        return ''
    monkeypatch.setattr(hb, 'gh', fake_gh)
    hb.main(['--dry-run'])
    assert sent == []


def test_coastguard_due_at_six_hours_not_before():
    now = at(15)
    r = runs(ais_ago=10, radar_ago=10, now=now)
    managed = hb.MANAGED + (hb.COASTGUARD,)
    r[hb.COASTGUARD[0]] = [run(now - timedelta(minutes=359))]
    assert hb.plan_dispatch(now, r, managed=managed)[0] == []
    r[hb.COASTGUARD[0]] = [run(now - timedelta(minutes=360))]
    assert hb.plan_dispatch(now, r, managed=managed)[0] == [hb.COASTGUARD[0]]


def test_queued_coastguard_does_not_get_displaced():
    now = at(3)
    r = runs(ais_ago=500, radar_ago=500, now=now)
    r[hb.COASTGUARD[0]] = [run(now, status='queued', conclusion=None)]
    assert hb.plan_dispatch(now, r)[0] == []


def test_enabled_coastguard_dispatch_is_live_but_not_enabled_by_default(monkeypatch):
    monkeypatch.setenv('MST_TRACKING_ENABLED', 'true')
    sent = []

    def fake_gh(*args):
        if args[:2] == ('workflow', 'list'):
            return workflow_states()
        if args[:2] == ('run', 'list'):
            workflow = args[args.index('--workflow') + 1]
            if workflow != hb.COASTGUARD[0]:
                return '[{"createdAt":"2099-01-01T00:00:00Z","status":"completed","conclusion":"success"}]'
            return '[]'
        sent.append(args)
        return ''

    monkeypatch.setattr(hb, 'gh', fake_gh)
    assert hb.main(['--ref', 'main']) == 0
    assert sent == [('workflow', 'run', hb.COASTGUARD[0], '--ref', 'main', '-f', 'dry_run=false')]


def test_dispatch_failure_logs_stderr_and_preserves_first_success(monkeypatch, capsys):
    monkeypatch.delenv('MST_TRACKING_ENABLED', raising=False)
    monkeypatch.setattr(hb, 'plan_dispatch', lambda *a, **kw: (
        ['update-ais.yml', 'cloudflare-radar.yml'], []))
    sent = []

    def fake_gh(*args):
        if args[:2] == ('workflow', 'list'):
            return workflow_states()
        if args[:2] == ('run', 'list'):
            return '[]'
        sent.append(args)
        if args[2] == 'cloudflare-radar.yml':
            raise subprocess.CalledProcessError(
                1, ['gh', *args], output='other output', stderr='HTTP 503: unavailable')
        return ''

    monkeypatch.setattr(hb, 'gh', fake_gh)
    assert hb.main(['--ref', 'main']) == 1
    assert [a[2] for a in sent] == ['update-ais.yml', 'cloudflare-radar.yml']
    captured = capsys.readouterr()
    assert '已派發 update-ais.yml' in captured.out
    assert '已派發 cloudflare-radar.yml' not in captured.out
    assert 'cloudflare-radar.yml' in captured.err
    assert 'ref=main' in captured.err and 'exit=1' in captured.err
    assert 'HTTP 503: unavailable' in captured.err


def test_dispatch_failure_stops_without_retry_or_next_dispatch(monkeypatch, capsys):
    monkeypatch.delenv('MST_TRACKING_ENABLED', raising=False)
    monkeypatch.setattr(hb, 'plan_dispatch', lambda *a, **kw: (
        ['update-ais.yml', 'cloudflare-radar.yml'], []))
    sent = []

    def fake_gh(*args):
        if args[:2] == ('workflow', 'list'):
            return workflow_states()
        if args[:2] == ('run', 'list'):
            return '[]'
        sent.append(args)
        raise subprocess.CalledProcessError(2, ['gh', *args], output='stdout detail', stderr='  ')

    monkeypatch.setattr(hb, 'gh', fake_gh)
    assert hb.main(['--ref', 'main']) == 1
    assert sent == [('workflow', 'run', 'update-ais.yml', '--ref', 'main')]
    captured = capsys.readouterr()
    assert '已派發' not in captured.out
    assert 'exit=2' in captured.err and 'stdout detail' in captured.err


def test_dispatch_failure_without_output_reports_exit_code(monkeypatch, capsys):
    monkeypatch.setattr(hb, 'plan_dispatch', lambda *a, **kw: (['cloudflare-radar.yml'], []))

    def fake_gh(*args):
        if args[:2] == ('workflow', 'list'):
            return workflow_states()
        if args[:2] == ('run', 'list'):
            return '[]'
        raise subprocess.CalledProcessError(1, ['gh', *args])

    monkeypatch.setattr(hb, 'gh', fake_gh)
    assert hb.main(['--ref', 'main']) == 1
    err = capsys.readouterr().err
    assert 'cloudflare-radar.yml' in err and 'exit=1' in err
    assert 'returned non-zero exit status 1' in err


def test_dispatch_oserror_is_reported(monkeypatch, capsys):
    monkeypatch.setattr(hb, 'plan_dispatch', lambda *a, **kw: (['cloudflare-radar.yml'], []))

    def fake_gh(*args):
        if args[:2] == ('workflow', 'list'):
            return workflow_states()
        if args[:2] == ('run', 'list'):
            return '[]'
        raise OSError('gh unavailable')

    monkeypatch.setattr(hb, 'gh', fake_gh)
    assert hb.main(['--ref', 'main']) == 1
    err = capsys.readouterr().err
    assert 'cloudflare-radar.yml' in err and 'gh unavailable' in err


def test_main_skips_disabled_radar_and_dispatches_coastguard(monkeypatch, capsys):
    monkeypatch.setenv('MST_TRACKING_ENABLED', 'true')
    sent = []

    def fake_gh(*args):
        if args[:2] == ('workflow', 'list'):
            assert '--all' in args
            return workflow_states(**{'cloudflare-radar.yml': 'disabled_manually'})
        if args[:2] == ('run', 'list'):
            return '[]'
        sent.append(args)
        return ''

    monkeypatch.setattr(hb, 'gh', fake_gh)
    assert hb.main(['--ref', 'main']) == 0
    assert sorted(a[2] for a in sent) == ['track-coastguard.yml', 'update-ais.yml']
    assert 'disabled_manually' in capsys.readouterr().out


def test_main_fails_closed_if_workflow_state_missing(monkeypatch, capsys):
    monkeypatch.delenv('MST_TRACKING_ENABLED', raising=False)
    sent = []

    def fake_gh(*args):
        if args[:2] == ('workflow', 'list'):
            return '[]'
        if args[:2] == ('run', 'list'):
            return '[]'
        sent.append(args)
        return ''

    monkeypatch.setattr(hb, 'gh', fake_gh)
    assert hb.main(['--ref', 'main']) == 1
    assert sent == []
    assert 'Missing workflow states' in capsys.readouterr().err


def test_disabled_workflow_waiting_run_still_blocks_dispatch(monkeypatch):
    monkeypatch.setenv('MST_TRACKING_ENABLED', 'true')
    sent = []

    def fake_gh(*args):
        if args[:2] == ('workflow', 'list'):
            return workflow_states(**{'cloudflare-radar.yml': 'disabled_manually'})
        if args[:2] == ('run', 'list'):
            if args[args.index('--workflow') + 1] == 'cloudflare-radar.yml':
                return json.dumps([run(at(3), status='queued', conclusion=None)])
            return '[]'
        sent.append(args)
        return ''

    monkeypatch.setattr(hb, 'gh', fake_gh)
    assert hb.main(['--ref', 'main']) == 0
    assert sent == []


# ── 資料新鮮度閘門（本機管線為主、Actions 備援）──

def test_fresh_data_skips_dispatch():
    """本機管線 20 分前已更新快照 → 即使 Actions 上次執行已逾期也不派發。"""
    chosen, reasons = hb.plan_dispatch(at(3), runs(ais_ago=300, radar_ago=10),
                                       data_ages={'update-ais.yml': 20})
    assert chosen == []
    assert any('本機管線' in r for r in reasons)


def test_stale_data_falls_back_to_run_history():
    """快照已舊（本機停擺）→ 照舊依上次執行計時派發。"""
    chosen, _ = hb.plan_dispatch(at(3), runs(ais_ago=55, radar_ago=10),
                                 data_ages={'update-ais.yml': 180})
    assert chosen == ['update-ais.yml']
    # 資料舊但 Actions 剛跑過（代理斷線）→ 不每 20 分鐘重試
    chosen, _ = hb.plan_dispatch(at(3), runs(ais_ago=20, radar_ago=10),
                                 data_ages={'update-ais.yml': 180})
    assert chosen == []


def test_unknown_data_age_keeps_old_behaviour():
    assert hb.plan_dispatch(at(3), runs(ais_ago=55, radar_ago=10),
                            data_ages={'update-ais.yml': None})[0] == ['update-ais.yml']


def test_data_age_min_reads_updated_at(tmp_path):
    p = tmp_path / 'snap.json'
    p.write_text(json.dumps({'updated_at': '2026-10-19T02:30:00+00:00'}), encoding='utf-8')
    assert hb.data_age_min(str(p), at(3)) == 30
    assert hb.data_age_min(str(tmp_path / 'missing.json'), at(3)) is None
    p.write_text('not json', encoding='utf-8')
    assert hb.data_age_min(str(p), at(3)) is None


def test_main_skips_ais_when_snapshot_fresh(monkeypatch, tmp_path):
    from datetime import datetime as _dt
    snap = tmp_path / 'ais_snapshot.json'
    snap.write_text(json.dumps({'updated_at': _dt.now(timezone.utc).isoformat()}), encoding='utf-8')
    monkeypatch.setattr(hb, 'DATA_FRESHNESS', {'update-ais.yml': str(snap)})
    monkeypatch.delenv('MST_TRACKING_ENABLED', raising=False)
    sent = []

    def fake_gh(*args):
        if args[:2] == ('workflow', 'list'):
            return workflow_states()
        if args[:2] == ('run', 'list'):
            return '[]'  # 沒有任何執行紀錄 → 不看資料的話全部逾期
        sent.append(args[2])
        return ''
    monkeypatch.setattr(hb, 'gh', fake_gh)
    assert hb.main(['--ref', 'main']) == 0
    assert sent == ['cloudflare-radar.yml']
