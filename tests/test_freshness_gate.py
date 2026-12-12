"""freshness_gate.py — 本機為主、Actions 備援的跳過判斷（純函式）。"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from freshness_gate import age_hours, decide, main  # noqa: E402

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


def _write(tmp_path, name, ts):
    p = tmp_path / name
    p.write_text(json.dumps({'updated_at': ts}), encoding='utf-8')
    return str(p)


def test_age_hours_parses_z_and_offset(tmp_path):
    p = _write(tmp_path, 'a.json', '2026-12-11T10:00:00Z')
    assert abs(age_hours(p, now=NOW) - 2.0) < 1e-9
    p = _write(tmp_path, 'b.json', '2026-12-11T18:00:00+08:00')
    assert abs(age_hours(p, now=NOW) - 2.0) < 1e-9


def test_age_hours_naive_is_utc(tmp_path):
    p = _write(tmp_path, 'a.json', '2026-12-11T11:00:00')
    assert abs(age_hours(p, now=NOW) - 1.0) < 1e-9


def test_age_hours_missing_or_bad(tmp_path):
    assert age_hours(str(tmp_path / 'nope.json'), now=NOW) is None
    p = _write(tmp_path, 'a.json', 'not-a-date')
    assert age_hours(p, now=NOW) is None
    bad = tmp_path / 'bad.json'
    bad.write_text('{', encoding='utf-8')
    assert age_hours(str(bad), now=NOW) is None


def test_decide_skips_only_when_all_fresh():
    assert decide({'a': 1.0, 'b': 2.9}, 3, 'schedule')[0] is True
    assert decide({'a': 1.0, 'b': 3.1}, 3, 'schedule')[0] is False


def test_decide_runs_when_unreadable():
    assert decide({'a': None}, 3, 'schedule')[0] is False
    assert decide({}, 3, 'schedule')[0] is False


def test_manual_dispatch_always_runs():
    assert decide({'a': 0.1}, 3, 'workflow_dispatch')[0] is False


def test_main_writes_github_output(tmp_path, monkeypatch):
    fresh = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    p = _write(tmp_path, 'snap.json', fresh)
    out = tmp_path / 'out.txt'
    monkeypatch.setenv('GITHUB_OUTPUT', str(out))
    monkeypatch.setenv('GITHUB_EVENT_NAME', 'schedule')
    assert main(['--file', p, '--max-age-hours', '3']) == 0
    assert out.read_text(encoding='utf-8').strip() == 'skip=true'
