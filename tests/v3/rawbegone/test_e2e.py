"""端到端：用本机 ffmpeg 生成带字幕轨的小视频，调用真实 ffprobe/ffmpeg 检测。"""

import shutil
import subprocess
from pathlib import Path

import pytest
from app.plugins.rawbegone import detector

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="本机没有 ffmpeg/ffprobe",
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _make_video(tmp_path: Path, name: str, subtitle: Path | None = None, codec: str = "srt",
                language: str = "chi") -> Path:
    """生成 2 秒黑屏视频，可选封装一条字幕轨。"""
    out = tmp_path / name
    command = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=2"]
    if subtitle is not None:
        command += ["-i", str(subtitle), "-map", "0:v", "-map", "1:s", "-c:s", codec,
                    "-metadata:s:s:0", f"language={language}"]
    command += ["-c:v", "mpeg4", str(out)]
    subprocess.run(command, check=True, capture_output=True, timeout=60)
    return out


def _ass_from_srt(tmp_path: Path, srt: Path) -> Path:
    """把 SRT 样例转成 ASS，用于验证 ASS 轨提取。"""
    out = tmp_path / (srt.stem + ".ass")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(srt), str(out)],
                   check=True, capture_output=True, timeout=60)
    return out


def _detect(path: Path) -> detector.Verdict:
    """在独立目录中检测，避免同目录外挂字幕干扰。"""
    return detector.detect(path, timeout=60)


def test_simplified_srt_track_passes(tmp_path):
    video = _make_video(tmp_path, "simp.mkv", FIXTURES / "simp.srt")
    result = _detect(video)
    assert result.verdict == detector.PASS, result


def test_simplified_ass_track_passes(tmp_path):
    ass = _ass_from_srt(tmp_path, FIXTURES / "simp.srt")
    video_dir = tmp_path / "v"
    video_dir.mkdir()
    video = _make_video(video_dir, "simp_ass.mkv", ass, codec="ass")
    result = _detect(video)
    assert result.verdict == detector.PASS, result


def test_traditional_track_blocks(tmp_path):
    video = _make_video(tmp_path, "trad.mkv", FIXTURES / "trad.srt")
    result = _detect(video)
    assert result.verdict == detector.BLOCK, result
    assert "繁体中文" in result.reasons[0]


def test_english_track_blocks(tmp_path):
    source = tmp_path / "eng_long.srt"
    blocks = (FIXTURES / "eng.srt").read_text(encoding="utf-8").strip().split("\n\n")
    entries = []
    for i in range(3):
        for j, block in enumerate(blocks):
            lines = block.splitlines()
            start = i * 20 + j * 3
            entries.append(f"{len(entries) + 1}\n00:00:{start:02d},000 --> 00:00:{start + 2:02d},000\n{lines[2]}")
    source.write_text("\n\n".join(entries) + "\n", encoding="utf-8")
    video = _make_video(tmp_path, "eng.mkv", source, language="eng")
    result = _detect(video)
    assert result.verdict == detector.BLOCK, result
    assert "英文" in result.reasons[0]


def test_no_subtitle_review(tmp_path):
    video = _make_video(tmp_path, "raw.mkv")
    result = _detect(video)
    assert result.verdict == detector.REVIEW, result


def test_external_subtitle_next_to_video(tmp_path):
    video = _make_video(tmp_path, "EP01.mkv")
    shutil.copy(FIXTURES / "simp.srt", tmp_path / "EP01.chs.srt")
    result = _detect(video)
    assert result.verdict == detector.PASS, result
