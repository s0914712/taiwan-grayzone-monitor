import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import notify_sts as N  # noqa: E402

ALERT = {'alert_id': 'x', 'findings': [
    {'sensor': 'optical', 'date': '2026-12-12', 'acquired': '2026-12-12T02:41+00:00', 'lat': 26.3, 'lon': 120.4,
     'classification': 'suspicious', 'risk_score': 55, 'duration_hours': 7.2,
     'vessels': [{'mmsi': '412000001', 'name': 'A '}, {'mmsi': '412000002', 'name': None}],
     'length_m': 120.0, 'peak_ratio': 9.1, 'reason': '可疑旁靠', 'img': 'optical_2026-12-12_26.3000_120.4000.jpg'}]}


def test_messages_text_and_pinned_image_url():
    m = N.build_messages(ALERT, 'o/r', 'abc123')
    assert m[0]['type'] == 'text' and '1 筆新發現' in m[0]['text'] and 'A ／ 412000002' in m[0]['text']
    assert m[1]['originalContentUrl'] == 'https://raw.githubusercontent.com/o/r/abc123/docs/sts_chips/optical_2026-12-12_26.3000_120.4000.jpg'


def test_no_findings_no_messages():
    assert N.build_messages({'findings': []}, 'o/r', 's') == []


def test_image_cap_and_line_limit():
    fs = [dict(ALERT['findings'][0], img=f'{i}.jpg') for i in range(9)]
    m = N.build_messages({'findings': fs}, 'o/r', 's')
    assert len(m) == 1 + N.MAX_IMAGES and len(m[0]['text']) <= 4900


def test_workflow_triggers_only_on_alert_file():
    wf = (Path(__file__).resolve().parents[1] / '.github' / 'workflows' / 'sts-line-notify.yml').read_text(encoding='utf-8')
    assert "paths: ['docs/sts_chips/alert.json']" in wf and 'group: line-push' in wf
