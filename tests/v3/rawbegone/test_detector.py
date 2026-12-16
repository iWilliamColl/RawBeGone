"""检测器裁决规则（替换 ffprobe 与 ffmpeg，完全离线）。"""

from pathlib import Path

from app.plugins.rawbegone import detector
from app.plugins.rawbegone.probe import (
    ERROR_FAILED,
    ERROR_MISSING,
    ERROR_TIMEOUT,
    ProbeResult,
    SubtitleStream,
)
from app.plugins.rawbegone.subtitles import ExtractResult, parse_srt

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SIMP = parse_srt((FIXTURES / "simp.srt").read_text(encoding="utf-8"))
TRAD = parse_srt((FIXTURES / "trad.srt").read_text(encoding="utf-8"))
ENG = parse_srt((FIXTURES / "eng.srt").read_text(encoding="utf-8")) * 2


def _stream(index, codec="subrip", language="", title="", kind="text"):
    return SubtitleStream(index=index, codec_name=codec, language=language, title=title, kind=kind)


def _run(tmp_path, streams=None, texts=None, probe_error=None, extract=None, external=None):
    video = tmp_path / "EP01.mkv"
    video.write_bytes(b"\0")
    for name, content in (external or {}).items():
        (tmp_path / name).write_text(content, encoding="utf-8")

    def probe_func(path, timeout, ffprobe=""):
        if probe_error:
            return ProbeResult(False, error="出错了", error_kind=probe_error)
        return ProbeResult(True, streams=streams or [])

    def extract_func(path, pairs, timeout, ffmpeg="", max_seconds=0):
        if extract is not None:
            return extract
        return ExtractResult(texts={i: texts[i] for i, _ in pairs if i in (texts or {})})

    return detector.detect(video, timeout=30, probe_func=probe_func, extract_func=extract_func)


def test_embedded_simplified_passes(tmp_path):
    result = _run(tmp_path, [_stream(2, language="eng"), _stream(3, language="chi")], {2: ENG, 3: SIMP})
    assert result.verdict == detector.PASS
    assert "#3" in result.reasons[0] and "简体中文" in result.reasons[0]


def test_bilingual_simp_trad_passes(tmp_path):
    lines = [x for pair in zip(SIMP, TRAD, strict=True) for x in pair]
    assert _run(tmp_path, [_stream(2)], {2: lines}).verdict == detector.PASS


def test_external_simplified_passes_without_probe(tmp_path):
    result = _run(tmp_path, probe_error=ERROR_MISSING,
                  external={"EP01.chs.srt": (FIXTURES / "simp.srt").read_text(encoding="utf-8")})
    assert result.verdict == detector.PASS
    assert "外挂字幕 EP01.chs.srt" in result.reasons[0]


def test_traditional_only_blocks(tmp_path):
    result = _run(tmp_path, [_stream(2, language="chi", title="繁體")], {2: TRAD})
    assert result.verdict == detector.BLOCK
    assert result.reasons == ["仅检测到繁体中文字幕"]


def test_traditional_and_english_blocks(tmp_path):
    result = _run(tmp_path, [_stream(2), _stream(3)], {2: TRAD, 3: ENG})
    assert result.verdict == detector.BLOCK
    assert "繁体中文" in result.reasons[0] and "英文" in result.reasons[0]


def test_english_only_blocks(tmp_path):
    result = _run(tmp_path, [_stream(2, language="eng")], {2: ENG})
    assert result.verdict == detector.BLOCK
    assert "英文" in result.reasons[0]


def test_external_traditional_and_no_embedded_blocks(tmp_path):
    result = _run(tmp_path, [], external={"EP01.cht.srt": (FIXTURES / "trad.srt").read_text(encoding="utf-8")})
    assert result.verdict == detector.BLOCK


def test_image_subtitles_review(tmp_path):
    result = _run(tmp_path, [_stream(4, codec="hdmv_pgs_subtitle", language="chi", title="简体", kind="image")])
    assert result.verdict == detector.REVIEW
    assert "OCR" in result.reasons[0] and "简体" in result.reasons[0]


def test_image_plus_traditional_is_review_not_block(tmp_path):
    streams = [_stream(2), _stream(4, codec="hdmv_pgs_subtitle", kind="image")]
    assert _run(tmp_path, streams, {2: TRAD}).verdict == detector.REVIEW


def test_image_plus_simplified_text_passes(tmp_path):
    streams = [_stream(2), _stream(4, codec="hdmv_pgs_subtitle", kind="image")]
    assert _run(tmp_path, streams, {2: SIMP}).verdict == detector.PASS


def test_no_subtitles_review(tmp_path):
    result = _run(tmp_path, [])
    assert result.verdict == detector.REVIEW
    assert "硬字幕" in result.reasons[0]


def test_simplified_tag_with_little_text_is_review(tmp_path):
    result = _run(tmp_path, [_stream(2, language="chs")], {2: ["你好"]})
    assert result.verdict == detector.REVIEW
    assert "标注为中文但文本过少" in result.reasons[0]


def test_probe_errors_review(tmp_path):
    for kind, word in ((ERROR_MISSING, "ffprobe"), (ERROR_TIMEOUT, "超时"), (ERROR_FAILED, "无法读取")):
        result = _run(tmp_path, probe_error=kind)
        assert result.verdict == detector.REVIEW
        assert word in result.reasons[0]


def test_extract_timeout_review(tmp_path):
    result = _run(tmp_path, [_stream(2)], extract=ExtractResult(timed_out=True))
    assert result.verdict == detector.REVIEW
    assert any("超时" in r for r in result.reasons)


def test_unknown_codec_review(tmp_path):
    result = _run(tmp_path, [_stream(2), _stream(6, codec="dvb_teletext", kind="unknown")], {2: ENG})
    assert result.verdict == detector.REVIEW


def test_verdict_roundtrip():
    verdict = detector.Verdict(detector.BLOCK, ["仅检测到繁体中文字幕"], [{"source": "embedded"}], 1.5)
    again = detector.Verdict.from_dict(verdict.to_dict())
    assert again == verdict
    assert again.label == "生肉拦截"


def test_reasons_avoid_reserved_words(tmp_path):
    reserved = ("目标文件", "媒体信息", "识别失败", "不覆盖")
    cases = [
        _run(tmp_path, [_stream(2)], {2: TRAD}),
        _run(tmp_path, []),
        _run(tmp_path, probe_error=ERROR_FAILED),
        _run(tmp_path, [_stream(4, codec="dvd_subtitle", kind="image")]),
    ]
    for case in cases:
        for reason in case.reasons:
            assert not any(word in reason for word in reserved)


def test_is_video():
    assert detector.is_video(Path("a.MKV"))
    assert not detector.is_video(Path("a.ass"))
    assert not detector.is_video(Path("a.iso"))


def test_transient_flag(tmp_path):
    assert _run(tmp_path, probe_error=ERROR_TIMEOUT).transient
    assert _run(tmp_path, [_stream(2)], extract=ExtractResult(timed_out=True)).transient
    assert not _run(tmp_path, []).transient
    assert not _run(tmp_path, [_stream(2)], {2: TRAD}).transient
    # 已确认简体时即使有其他问题也直接放行，且不标记为临时
    assert not _run(tmp_path, [_stream(2), _stream(3)], {2: SIMP}).transient
