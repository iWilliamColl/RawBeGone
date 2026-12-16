"""外挂字幕匹配、编码读取、SRT/ASS 清洗与内封提取命令。"""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.plugins.rawbegone import subtitles
from app.plugins.rawbegone.detector import VIDEO_EXTS

SIMP = "我们现在就出发吧，这里没有时间了。你说的话我都听见了，为什么还不开门？"
TRAD = "我們現在就出發吧，這裡沒有時間了。你說的話我都聽見了，為什麼還不開門？"


def _touch(path: Path, content: str = "x") -> Path:
    path.write_text(content, encoding="utf-8")
    return path


def test_find_external_subtitles(tmp_path):
    video = _touch(tmp_path / "Show.S01E01.1080p.mkv")
    a = _touch(tmp_path / "Show.S01E01.1080p.chs.ass")
    b = _touch(tmp_path / "show.s01e01.1080p.CHT.SRT")  # 大小写不敏感
    _touch(tmp_path / "Show.S01E01.1080p.sup")  # 图形字幕不参与文本分析
    _touch(tmp_path / "Show.S01E011.1080p.chs.ass")  # 不同集
    _touch(tmp_path / "Other.S01E01.chs.ass")
    found = subtitles.find_external_subtitles(video)
    assert sorted(found) == sorted([a, b])


def test_stem_prefix_requires_separator(tmp_path):
    video = _touch(tmp_path / "EP01.mkv")
    _touch(tmp_path / "EP010.ass")
    keep = _touch(tmp_path / "EP01_chs.ass")
    assert subtitles.find_external_subtitles(video) == [keep]


def test_find_main_video(tmp_path):
    video = _touch(tmp_path / "EP01.mkv")
    _touch(tmp_path / "EP0.mkv")
    sub = _touch(tmp_path / "EP01.chs.ass")
    audio = _touch(tmp_path / "EP01.mka")
    orphan = _touch(tmp_path / "Bonus.ass")
    assert subtitles.find_main_video(sub, VIDEO_EXTS) == video
    assert subtitles.find_main_video(audio, VIDEO_EXTS) == video
    assert subtitles.find_main_video(orphan, VIDEO_EXTS) is None


@pytest.mark.parametrize("encoding,text,expected", [
    ("utf-8", SIMP, "utf-8"),
    ("utf-8-sig", SIMP, "utf-8-sig"),
    ("utf-16", SIMP, "utf-16"),
    ("gb18030", SIMP, "gb18030"),
    ("big5", TRAD, "big5"),
])
def test_read_encodings(tmp_path, encoding, text, expected):
    path = tmp_path / "sub.srt"
    path.write_bytes(text.encode(encoding))
    decoded, detected = subtitles.read_subtitle_file(path)
    assert decoded == text
    assert detected == expected


def test_read_limit_truncates_cleanly(tmp_path):
    path = tmp_path / "big.srt"
    path.write_bytes((SIMP * 100).encode("utf-8"))
    decoded, encoding = subtitles.read_subtitle_file(path, max_bytes=1001)
    assert encoding == "utf-8"
    assert decoded and SIMP.startswith(decoded[: len(SIMP)][:10])
    assert "�" not in decoded


def test_parse_srt(fixtures_dir):
    lines = subtitles.parse_srt((fixtures_dir / "simp.srt").read_text(encoding="utf-8"))
    assert lines[0] == "我们现在就出发吧，这里没有时间了。"
    assert lines[1] == "你说的话我都听见了，为什么还不开门？"  # 去掉 <i> 标签
    assert lines[2] == "他们会来找我们的，对不对？"  # 去掉 {\an8}
    assert len(lines) == 5
    assert not any("-->" in line or line.isdigit() for line in lines)


def test_parse_ass_strips_effects_and_tags(fixtures_dir):
    lines = subtitles.parse_ass((fixtures_dir / "bilingual_zh_ja.ass").read_text(encoding="utf-8"))
    joined = "\n".join(lines)
    assert "夢を見ていた" not in joined  # OP 样式
    assert "東京駅" not in joined  # Sign 样式
    assert "m 0 0 l" not in joined  # 绘图模式
    assert "字幕组的说明" not in joined  # 角色名为「注释」
    assert "{" not in joined and "\\N" not in joined and "\\h" not in joined
    assert "我们现在就出发吧，这里没有时间了。" in lines
    assert "今すぐ出発しよう、ここには時間がない。" in lines


def test_parse_subtitle_text_autodetects_ass(fixtures_dir):
    text = (fixtures_dir / "japanese.ass").read_text(encoding="utf-8")
    assert subtitles.parse_subtitle_text(text) == subtitles.parse_ass(text)


def test_build_extract_command(tmp_path):
    command, outputs = subtitles.build_extract_command(
        "ffmpeg", Path("/v/a.mkv"), [(2, "ass"), (3, "subrip")], tmp_path, 1800)
    assert command[:3] == ["ffmpeg", "-nostdin", "-hide_banner"]
    assert "file:/v/a.mkv" in command
    assert outputs[2].suffix == ".ass" and outputs[3].suffix == ".srt"
    assert command.count("-map") == 2 and "0:2" in command and "0:3" in command
    assert command.count("-t") == 2


def test_extract_combined_then_fallback(monkeypatch):
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        outputs = [Path(arg[5:]) for arg in command if arg.startswith("file:") and "rawbegone_" in arg]
        if len(outputs) > 1:
            return SimpleNamespace(returncode=1, stderr=b"Subtitle encoding failed")
        index = int(command[command.index("-map") + 1].split(":")[1])
        if index == 3:
            return SimpleNamespace(returncode=1, stderr=b"broken stream")
        outputs[0].write_text("1\n00:00:01,000 --> 00:00:02,000\n" + SIMP + "\n", encoding="utf-8")
        return SimpleNamespace(returncode=0, stderr=b"")

    result = subtitles.extract_embedded_texts(Path("/v/a.mkv"), [(2, "subrip"), (3, "subrip")], timeout=30,
                                              runner=runner)
    assert len(calls) == 3
    assert result.texts[2] == [SIMP]
    assert "broken stream" in result.errors[3]
    assert not result.timed_out


def test_extract_timeout(monkeypatch):
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")

    def runner(command, **kwargs):
        raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=kwargs["timeout"])

    result = subtitles.extract_embedded_texts(Path("/v/a.mkv"), [(2, "ass")], timeout=5, runner=runner)
    assert result.timed_out and not result.texts


def test_extract_without_ffmpeg(monkeypatch):
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: None)
    result = subtitles.extract_embedded_texts(Path("/v/a.mkv"), [(2, "ass")], timeout=5)
    assert "ffmpeg" in result.error
