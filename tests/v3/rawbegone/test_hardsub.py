"""硬字幕检测：评分、判定与抽帧流程（替换 ffmpeg，完全离线）。"""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.plugins.rawbegone import hardsub as hs

WIDTH = hs.STRIP_WIDTH
HEIGHT = 120  # 640x480 视频的底部条带高度


def make_strip(band_at=None, bars=False, background=90, shift=0):
    """生成灰度条带：可选在 band_at 行画一行「文字」（白色笔画加黑色描边），或全高竖条纹。"""
    pixels = bytearray([background]) * (WIDTH * HEIGHT)
    if bars:
        for y in range(HEIGHT):
            for x in range(0, WIDTH, 16):
                for dx in range(8):
                    pixels[y * WIDTH + x + dx] = 230
    if band_at is not None:
        for y in range(band_at, min(HEIGHT, band_at + 14)):
            for x in range(200 + shift, 440 + shift):
                phase = (x - shift) % 24
                if phase >= 20:  # 字间空隙
                    continue
                pixels[y * WIDTH + x] = 235 if phase % 5 < 2 else 20
    return bytes(pixels)


def test_strip_geometry():
    assert hs.strip_geometry(1440, 1080) == (480, 120)
    assert hs.strip_geometry(1920, 1080) == (360, 90)
    assert hs.strip_geometry(640, 480) == (480, 120)


def test_text_band_is_hit():
    score = hs.score_frame(make_strip(band_at=95), WIDTH, HEIGHT)
    assert score.is_hit
    assert 85 <= score.position <= 100


def test_uniform_detail_is_not_hit():
    """全高竖条纹：每行密度相同，没有突出的文字带。"""
    assert not hs.score_frame(make_strip(bars=True), WIDTH, HEIGHT).is_hit


def test_band_in_upper_strip_is_not_hit():
    assert not hs.score_frame(make_strip(band_at=5), WIDTH, HEIGHT).is_hit


def test_blank_frame_is_not_hit():
    assert not hs.score_frame(make_strip(), WIDTH, HEIGHT).is_hit


def _scores(hit_positions, blanks):
    frames = [make_strip(band_at=p) for p in hit_positions] + [make_strip()] * blanks
    return [hs.score_frame(f, WIDTH, HEIGHT) for f in frames]


def test_classify_found():
    result = hs.classify(_scores([95] * 6, 10), "seek")
    assert result.status == hs.FOUND and result.hits == 6 and result.valid == 16


def test_classify_none():
    result = hs.classify(_scores([], 16))
    assert result.status == hs.NONE and not result.transient


def test_classify_scattered_hits_are_not_found():
    """命中位置分散（画面细节）不算硬字幕。"""
    result = hs.classify(_scores([40, 60, 80, 100], 12))
    assert result.status in (hs.NONE, hs.UNSURE)
    assert result.status != hs.FOUND


def test_classify_unsure():
    assert hs.classify(_scores([95] * 3, 13)).status == hs.UNSURE


def test_classify_too_few_frames():
    result = hs.classify(_scores([], 5))
    assert result.status == hs.ERROR and result.transient


def test_classify_early_stop_with_few_frames():
    assert hs.classify(_scores([95] * 6, 0)).status == hs.FOUND


def test_sample_times_interleaved_and_in_range():
    times = hs.sample_times(1000)
    assert len(times) == hs.SAMPLE_COUNT == len(set(times))
    assert min(times) == pytest.approx(200) and max(times) == pytest.approx(800)
    assert times[1] == pytest.approx(200 + 600 * 8 / 15)  # 第二个样本已在中段
    assert hs.sample_times(0) == []


class FakeFFmpeg:
    """按命令类型返回预设画面；记录调用。"""

    def __init__(self, seek_frames, sequential=b"", seek_stderr=b""):
        self.seek_frames = list(seek_frames)
        self.sequential = sequential
        self.seek_stderr = seek_stderr
        self.commands = []

    def __call__(self, command, capture_output=True, timeout=None, check=False):
        self.commands.append(command)
        if "-ss" in command:
            frame = self.seek_frames.pop(0) if self.seek_frames else make_strip()
            return SimpleNamespace(returncode=0, stdout=frame, stderr=self.seek_stderr)
        return SimpleNamespace(returncode=0, stdout=self.sequential, stderr=b"")


@pytest.fixture(autouse=True)
def fake_binary(monkeypatch):
    monkeypatch.setattr(hs, "find_ffmpeg", lambda configured="": "/usr/bin/ffmpeg")


def _detect(runner, clock=None, **kwargs):
    params = dict(width=640, height=480, duration=1440, timeout=60, runner=runner)
    if clock is not None:
        params["clock"] = clock
    params.update(kwargs)
    return hs.detect_hardsub(Path("/media/-weird.mkv"), 1, **params)


def test_seek_found_stops_early():
    runner = FakeFFmpeg([make_strip(band_at=95, shift=i) for i in range(16)])
    result = _detect(runner)
    assert result.status == hs.FOUND and result.method == "seek"
    assert len(runner.commands) == hs.EARLY_STOP_HITS
    command = runner.commands[0]
    assert "file:/media/-weird.mkv" in command and command[command.index("-map") + 1] == "0:1"
    assert "nokey" in command


def test_seek_none_reads_all_samples():
    runner = FakeFFmpeg([])
    result = _detect(runner)
    assert result.status == hs.NONE and len(runner.commands) == hs.SAMPLE_COUNT


def test_decode_errors_fall_back_to_sequential():
    sequential = b"".join(make_strip() for _ in range(16))
    runner = FakeFFmpeg([], sequential=sequential, seek_stderr=b"[h264] error while decoding MB 2 2")
    result = _detect(runner)
    assert result.status == hs.NONE and result.method == "sequential" and result.valid == 16
    assert len(runner.commands) == 3  # 两次跳转出现坏帧后改为一次顺序读取
    last = runner.commands[-1]
    assert "-ss" not in last and any("select=" in part for part in last)


def test_sequential_timeout_is_transient():
    def runner(command, **kwargs):
        if "-ss" in command:
            return SimpleNamespace(returncode=0, stdout=make_strip(), stderr=b"error while decoding")
        raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=kwargs["timeout"])

    result = _detect(runner)
    assert result.status == hs.ERROR and result.transient and "超时" in result.error


def test_missing_ffmpeg(monkeypatch):
    monkeypatch.setattr(hs, "find_ffmpeg", lambda configured="": "")
    result = _detect(FakeFFmpeg([]))
    assert result.status == hs.ERROR and result.transient


def test_budget_exhausted_is_transient():
    ticks = iter(range(0, 1000, 20))  # 每次取时间前进 20 秒，60 秒预算只够两三帧
    result = _detect(FakeFFmpeg([]), clock=lambda: next(ticks))
    assert result.status == hs.ERROR and result.transient and "超时" in result.error


def test_missing_geometry():
    result = _detect(FakeFFmpeg([]), width=0)
    assert result.status == hs.ERROR and result.transient


def test_sequential_read_failure_is_transient():
    def runner(command, **kwargs):
        if "-ss" in command:
            return SimpleNamespace(returncode=0, stdout=make_strip(), stderr=b"error while decoding")
        return SimpleNamespace(returncode=1, stdout=b"", stderr=b"Input/output error")

    result = _detect(runner)
    assert result.status == hs.ERROR and result.transient and result.method == "sequential"
    assert "Input/output error" in result.error


def test_evidence_dict():
    result = hs.classify(_scores([95] * 6, 10), "seek")
    data = result.to_dict()
    assert data["source"] == "hardsub" and data["result"] == hs.FOUND and data["hits"] == 6
    assert 0.7 <= data["band"] <= 0.85
