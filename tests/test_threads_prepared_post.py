"""publish_threads.publish_prepared：已確認貼文的檢查（不連網、不發文）。"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import publish_threads as P  # noqa: E402


def write_post(tmp_path, text, images=()):
    (tmp_path / "data" / "threads").mkdir(parents=True)
    for img in images:
        (tmp_path / img).write_bytes(b"png")
    (tmp_path / "data/threads/post.json").write_text(json.dumps({"text": text, "images": list(images)}), encoding="utf-8")
    return "data/threads/post.json"


def test_dry_run_pins_image_to_commit(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(P, "BASE_DIR", tmp_path)
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_SHA", "abc123")
    f = write_post(tmp_path, "測試貼文", ["data/threads/map.png"])
    P.publish_prepared(f, dry_run=True)
    out = capsys.readouterr().out
    assert "https://raw.githubusercontent.com/o/r/abc123/data/threads/map.png" in out
    assert "Dry-run" in out


def test_too_long_fails_instead_of_truncating(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "BASE_DIR", tmp_path)
    limit = P.THREADS_MAX_CHARS - P.THREADS_IMAGE_CHARS
    f = write_post(tmp_path, "字" * (limit + 1), ["data/threads/map.png"])
    with pytest.raises(SystemExit):
        P.publish_prepared(f, dry_run=True)


def test_missing_image_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "BASE_DIR", tmp_path)
    f = write_post(tmp_path, "ok")
    data = json.loads((tmp_path / f).read_text(encoding="utf-8"))
    data["images"] = ["data/threads/nope.png"]
    (tmp_path / f).write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SystemExit):
        P.publish_prepared(f, dry_run=True)


def test_expired_token_stops_before_publishing(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "BASE_DIR", tmp_path)
    for k in ("THREADS_USER_ID", "THREADS_ACCESS_TOKEN", "THREADS_APP_SECRET"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setattr(P, "check_threads_token", lambda *a: False)
    called = []
    monkeypatch.setattr(P, "publish_to_threads", lambda *a, **k: called.append(a))
    f = write_post(tmp_path, "ok")
    with pytest.raises(SystemExit):
        P.publish_prepared(f, dry_run=False)
    assert called == []
