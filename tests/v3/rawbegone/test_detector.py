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


# ---------------------------------------------------------------- 硬字幕


def _run_hardsub(tmp_path, status, streams=None, texts=None, enabled=True, transient=False):
    from app.plugins.rawbegone import hardsub as hs
    from app.plugins.rawbegone.probe import VideoInfo

    video = tmp_path / "EP01.mkv"
    video.write_bytes(b"\0")
    calls = []

    def probe_func(path, timeout, ffprobe=""):
        return ProbeResult(True, streams=streams or [], video=VideoInfo(0, 1920, 1080, 1440.0))

    def extract_func(path, pairs, timeout, ffmpeg="", max_seconds=0):
        return ExtractResult(texts={i: texts[i] for i, _ in pairs if i in (texts or {})})

    def hardsub_func(path, index, width, height, duration, timeout, ffmpeg=""):
        calls.append((index, width, height, duration))
        return hs.HardsubResult(status, valid=16, hits=8 if status == hs.FOUND else 0, method="seek",
                                error="测试错误" if status == hs.ERROR else "", transient=transient)

    verdict = detector.detect(video, timeout=30, probe_func=probe_func, extract_func=extract_func,
                              hardsub=enabled, hardsub_func=hardsub_func)
    return verdict, calls


def test_no_subtitle_with_hardsub_passes(tmp_path):
    verdict, calls = _run_hardsub(tmp_path, "found")
    assert verdict.verdict == detector.PASS and "硬字幕" in verdict.reasons[0]
    assert calls == [(0, 1920, 1080, 1440.0)]
    assert verdict.evidence[-1]["source"] == "hardsub"


def test_no_subtitle_without_hardsub_blocks(tmp_path):
    verdict, _ = _run_hardsub(tmp_path, "none")
    assert verdict.verdict == detector.BLOCK and "未检测到硬字幕" in verdict.reasons[0]
    assert not verdict.transient


def test_no_subtitle_hardsub_unsure_reviews(tmp_path):
    verdict, _ = _run_hardsub(tmp_path, "unsure")
    assert verdict.verdict == detector.REVIEW and not verdict.transient


def test_no_subtitle_hardsub_error_is_transient(tmp_path):
    verdict, _ = _run_hardsub(tmp_path, "error", transient=True)
    assert verdict.verdict == detector.REVIEW and verdict.transient and "测试错误" in verdict.reasons[0]


def test_hardsub_disabled_keeps_review(tmp_path):
    verdict, calls = _run_hardsub(tmp_path, "found", enabled=False)
    assert verdict.verdict == detector.REVIEW and calls == []


def test_english_track_with_hardsub_passes(tmp_path):
    verdict, calls = _run_hardsub(tmp_path, "found", [_stream(2, language="eng")], {2: ENG})
    assert verdict.verdict == detector.PASS and calls


def test_english_track_without_hardsub_still_blocks(tmp_path):
    verdict, _ = _run_hardsub(tmp_path, "none", [_stream(2, language="eng")], {2: ENG})
    assert verdict.verdict == detector.BLOCK


def test_traditional_track_skips_hardsub(tmp_path):
    verdict, calls = _run_hardsub(tmp_path, "found", [_stream(2)], {2: TRAD})
    assert verdict.verdict == detector.BLOCK and calls == []


def test_simplified_track_skips_hardsub(tmp_path):
    verdict, calls = _run_hardsub(tmp_path, "found", [_stream(2)], {2: SIMP})
    assert verdict.verdict == detector.PASS and calls == []


def test_image_subtitle_without_hardsub_reviews_with_note(tmp_path):
    verdict, _ = _run_hardsub(tmp_path, "none", [_stream(2, codec="hdmv_pgs_subtitle", kind="image")])
    assert verdict.verdict == detector.REVIEW
    assert verdict.reasons[-1] == "画面未检测到硬字幕"


def test_hardsub_error_is_always_transient(tmp_path):
    """硬字幕检测出错时，即使检测模块未标记临时，也不能写入持久缓存或据此拦截。"""
    verdict, _ = _run_hardsub(tmp_path, "error", transient=False)
    assert verdict.verdict == detector.REVIEW and verdict.transient


def test_english_track_hardsub_unsure_reviews(tmp_path):
    verdict, _ = _run_hardsub(tmp_path, "unsure", [_stream(2, language="eng")], {2: ENG})
    assert verdict.verdict == detector.REVIEW and not verdict.transient
    assert verdict.reasons == ["仅检测到英文字幕", "画面疑似有硬字幕但不足以确认"]


def test_english_track_hardsub_error_is_transient_review(tmp_path):
    verdict, _ = _run_hardsub(tmp_path, "error", [_stream(2, language="eng")], {2: ENG})
    assert verdict.verdict == detector.REVIEW and verdict.transient
    assert verdict.reasons == ["仅检测到英文字幕", "硬字幕检测未完成：测试错误"]


def test_image_subtitle_hardsub_error_is_transient(tmp_path):
    verdict, _ = _run_hardsub(tmp_path, "error", [_stream(2, codec="hdmv_pgs_subtitle", kind="image")])
    assert verdict.verdict == detector.REVIEW and verdict.transient
    assert verdict.reasons[-1] == "硬字幕检测未完成：测试错误"


def test_hardsub_takes_priority_over_image_subtitle(tmp_path):
    """检测到字幕优先于语言判断：有无法分析的图形字幕时，检测到硬字幕仍放行。"""
    verdict, _ = _run_hardsub(tmp_path, "found", [_stream(2, codec="hdmv_pgs_subtitle", kind="image")])
    assert verdict.verdict == detector.PASS
    assert verdict.reasons == ["画面检测到内嵌字幕（硬字幕，未识别语言）"]
