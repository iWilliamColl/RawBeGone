"""ffprobe 输出解析与调用错误区分。"""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

from app.plugins.rawbegone import probe


def test_parse_streams(fixtures_dir):
    payload = json.loads((fixtures_dir / "ffprobe_mixed.json").read_text(encoding="utf-8"))
    streams = probe.parse_streams(payload)
    assert [s.index for s in streams] == [2, 3, 4, 5, 6]
    ass, srt, pgs, mov, teletext = streams
    assert ass.is_text and ass.language == "chi" and ass.title == "简体中文" and ass.default
    assert srt.is_text and srt.title == "繁體中文"
    assert pgs.is_image and pgs.forced
    assert mov.is_text and mov.language == "jpn"
    assert teletext.kind == probe.KIND_UNKNOWN


def test_parse_empty(fixtures_dir):
    payload = json.loads((fixtures_dir / "ffprobe_empty.json").read_text(encoding="utf-8"))
    assert probe.parse_streams(payload) == []


def test_command_uses_file_prefix():
    command = probe.build_command("ffprobe", Path("/media/-weird name.mkv"))
    assert command[-1] == "file:/media/-weird name.mkv"
    assert "-select_streams" in command and "s" in command


def test_missing_ffprobe(monkeypatch):
    monkeypatch.setattr(probe.shutil, "which", lambda name: None)
    result = probe.probe_subtitles(Path("/x.mkv"), timeout=5)
    assert not result.ok and result.error_kind == probe.ERROR_MISSING


def test_timeout(monkeypatch):
    monkeypatch.setattr(probe.shutil, "which", lambda name: "/usr/bin/ffprobe")

    def runner(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="ffprobe", timeout=kwargs["timeout"])

    result = probe.probe_subtitles(Path("/x.mkv"), timeout=5, runner=runner)
    assert not result.ok and result.error_kind == probe.ERROR_TIMEOUT


def test_failure_and_success(monkeypatch, fixtures_dir):
    monkeypatch.setattr(probe.shutil, "which", lambda name: "/usr/bin/ffprobe")
    failed = probe.probe_subtitles(
        Path("/x.mkv"), timeout=5,
        runner=lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="Invalid data found"),
    )
    assert not failed.ok and failed.error_kind == probe.ERROR_FAILED and "Invalid data" in failed.error

    text = (fixtures_dir / "ffprobe_mixed.json").read_text(encoding="utf-8")
    ok = probe.probe_subtitles(
        Path("/x.mkv"), timeout=5, runner=lambda *a, **k: SimpleNamespace(returncode=0, stdout=text, stderr=""),
    )
    assert ok.ok and len(ok.streams) == 5
