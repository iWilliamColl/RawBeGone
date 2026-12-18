"""综合外挂字幕与内封字幕给出裁决。

本模块不依赖 MoviePilot 宿主。裁决含义：

- pass：熟肉放行，任一来源的文本分析确认含简体中文（含简繁双语）；或没有确认的中文字幕，
  但画面检测到内嵌字幕（硬字幕，不识别语言）。检测到字幕优先于语言判断：
  即使另有图形字幕、文本过少等无法确认语言的轨道，检测到硬字幕也直接放行；
- block：生肉拦截，全部字幕都已确认是繁体中文或非中文，且没有无法分析的字幕；
  或没有任何字幕轨，画面也未检测到硬字幕；
- review：待复核，存在图形字幕、文本过少、硬字幕不确定、超时或工具不可用等无法确认的情况；
  硬字幕检测出错（未完成）一律视为临时，不长期缓存，强制模式下也不拦截；
- skip：跳过，不属于检测范围（由调用方使用）。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import hardsub as hs
from . import lang
from .probe import ERROR_MISSING, ERROR_TIMEOUT, ProbeResult, probe_subtitles
from .subtitles import (
    DEFAULT_EXTRACT_SECONDS,
    ExtractResult,
    extract_embedded_texts,
    find_external_subtitles,
    parse_subtitle_text,
    read_subtitle_file,
)

PASS = "pass"
BLOCK = "block"
REVIEW = "review"
SKIP = "skip"

VERDICT_LABELS = {
    PASS: "熟肉放行",
    BLOCK: "生肉拦截",
    REVIEW: "待复核",
    SKIP: "跳过",
}

# 由检测器处理的视频扩展名（不含点）；ISO/VOB 等光盘格式无法直接读取字幕，不在检测范围
VIDEO_EXTS: frozenset[str] = frozenset({
    "mkv", "mp4", "m4v", "m2ts", "mts", "ts", "avi", "mov", "wmv", "flv", "webm",
    "rmvb", "rm", "mpg", "mpeg", "3gp", "f4v", "ogv", "divx",
})

_CHINESE_OK = (lang.ZH_HANS, lang.ZH_MIXED)
_HANT_LABEL = "繁体中文"
_HARD_NOTES = {hs.NONE: "画面未检测到硬字幕", hs.UNSURE: "画面疑似有硬字幕但不足以确认"}
_RESULT_LABELS = {
    lang.ZH_HANS: "简体中文",
    lang.ZH_MIXED: "简繁双语",
    lang.ZH_HANT: "繁体中文",
    lang.NON_CHINESE: "非中文",
    lang.INSUFFICIENT: "文本过少",
}


@dataclass
class Verdict:
    """检测裁决、原因、证据与耗时（秒）。

    transient 为 True 表示裁决受超时、工具不可用等临时因素影响，不宜长期缓存。
    """

    verdict: str
    reasons: list[str] = field(default_factory=list)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    duration: float = 0.0
    transient: bool = False

    @property
    def label(self) -> str:
        """裁决的中文名称。"""
        return VERDICT_LABELS.get(self.verdict, self.verdict)

    @property
    def reason_text(self) -> str:
        """用中文分号连接的原因文字。"""
        return "；".join(self.reasons)

    def to_dict(self) -> dict[str, Any]:
        """转换为可持久化的字典。"""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Verdict:
        """从持久化字典还原裁决。"""
        return cls(
            verdict=str(data.get("verdict") or REVIEW),
            reasons=list(data.get("reasons") or []),
            evidence=list(data.get("evidence") or []),
            duration=float(data.get("duration") or 0.0),
            transient=bool(data.get("transient")),
        )


def is_video(path: Path) -> bool:
    """按扩展名判断是否为视频文件。"""
    return path.suffix.lower().lstrip(".") in VIDEO_EXTS


def _describe(result: str, script: str) -> str:
    """把文本判定结果转成用于原因描述的中文。"""
    if result == lang.NON_CHINESE and script:
        return script
    return _RESULT_LABELS.get(result, result)


def detect(
    video_path: Path,
    timeout: float = 60,
    *,
    ffprobe: str = "",
    ffmpeg: str = "",
    extract_seconds: int = DEFAULT_EXTRACT_SECONDS,
    probe_func: Callable[..., ProbeResult] = probe_subtitles,
    extract_func: Callable[..., ExtractResult] = extract_embedded_texts,
    find_external: Callable[[Path], list[Path]] = find_external_subtitles,
    read_file: Callable[[Path], tuple[str, str]] = read_subtitle_file,
    hardsub: bool = True,
    hardsub_func: Callable[..., hs.HardsubResult] = hs.detect_hardsub,
    clock: Callable[[], float] = time.monotonic,
) -> Verdict:
    """检测单个视频文件是否带有简体中文字幕。

    :param video_path: 本地视频文件路径
    :param timeout: 总时间预算（秒），ffprobe 与 ffmpeg 共享
    :param extract_seconds: 内封字幕最多提取的影片时长（秒）
    :param hardsub: 没有确认的中文字幕时，是否检测画面内嵌字幕
    """
    start = clock()
    deadline = start + max(1.0, float(timeout))
    evidence: list[dict[str, Any]] = []

    confirmed: list[str] = []  # 已确认为繁体中文或非中文的来源描述
    uncertain: list[str] = []  # 无法确认语言的来源描述（导致复核）
    transient = False  # 是否出现超时、读取失败等临时问题

    def finish(verdict: str, reasons: list[str], temporary: bool = False) -> Verdict:
        """生成裁决并记录耗时；放行与拦截裁决不受临时问题影响。"""
        return Verdict(verdict, reasons, evidence, round(clock() - start, 3),
                       transient=verdict == REVIEW and (temporary or transient))

    # 1. 外挂字幕：读取快，优先分析
    for sub in find_external(video_path):
        item: dict[str, Any] = {"source": "external", "file": sub.name}
        try:
            text, encoding = read_file(sub)
        except OSError as err:
            item.update(result="error", error=str(err))
            evidence.append(item)
            uncertain.append(f"外挂字幕 {sub.name} 无法读取")
            transient = True
            continue
        analysis = lang.analyze_chinese(parse_subtitle_text(text, sub.suffix))
        item.update(analysis.to_dict(), encoding=encoding)
        evidence.append(item)
        if analysis.result in _CHINESE_OK:
            return finish(PASS, [f"外挂字幕 {sub.name} 为{_describe(analysis.result, '')}"])
        if analysis.result == lang.INSUFFICIENT:
            uncertain.append(f"外挂字幕 {sub.name} 文本过少")
        else:
            confirmed.append(_describe(analysis.result, analysis.script))

    # 2. 内封字幕流信息
    remaining = deadline - clock()
    if remaining <= 0:
        return finish(REVIEW, ["检测超时，未能读取内封字幕"], True)
    probed = probe_func(video_path, timeout=remaining, ffprobe=ffprobe)
    if not probed.ok:
        evidence.append({"source": "ffprobe", "error": probed.error, "error_kind": probed.error_kind})
        if probed.error_kind == ERROR_MISSING:
            return finish(REVIEW, ["未找到 ffprobe，无法检测内封字幕"], True)
        if probed.error_kind == ERROR_TIMEOUT:
            return finish(REVIEW, ["检测超时，未能读取内封字幕"], True)
        return finish(REVIEW, [f"无法读取内封字幕：{probed.error}"], True)

    text_streams = [s for s in probed.streams if s.is_text]
    image_streams = [s for s in probed.streams if s.is_image]
    unknown_streams = [s for s in probed.streams if not s.is_text and not s.is_image]

    # 3. 内封文本字幕：一次提取全部文本轨
    extracted = ExtractResult()
    if text_streams:
        remaining = deadline - clock()
        if remaining <= 0:
            extracted.timed_out = True
        else:
            extracted = extract_func(
                video_path,
                [(s.index, s.codec_name) for s in text_streams],
                timeout=remaining,
                ffmpeg=ffmpeg,
                max_seconds=extract_seconds,
            )
    for stream in text_streams:
        item = {"source": "embedded", **stream.to_dict()}
        hint = lang.tag_hint(stream.language, stream.title)
        item["hint"] = hint
        lines = extracted.texts.get(stream.index)
        if lines is None:
            item["result"] = "error"
            item["error"] = extracted.errors.get(stream.index) or extracted.error or (
                "提取超时" if extracted.timed_out else "未能提取")
            evidence.append(item)
            uncertain.append(f"内封字幕轨 #{stream.index} 未能提取")
            transient = True
            continue
        analysis = lang.analyze_chinese(lines)
        item.update(analysis.to_dict())
        evidence.append(item)
        if analysis.result in _CHINESE_OK:
            return finish(PASS, [f"内封字幕轨 #{stream.index} 为{_describe(analysis.result, '')}"])
        if analysis.result == lang.INSUFFICIENT:
            if hint in (lang.ZH_HANS, lang.ZH_MIXED, "zh"):
                uncertain.append(f"内封字幕轨 #{stream.index} 标注为中文但文本过少")
            else:
                uncertain.append(f"内封字幕轨 #{stream.index} 文本过少")
        else:
            confirmed.append(_describe(analysis.result, analysis.script))

    for stream in image_streams + unknown_streams:
        item = {"source": "embedded", **stream.to_dict(), "hint": lang.tag_hint(stream.language, stream.title),
                "result": "unanalyzed"}
        evidence.append(item)

    # 4. 硬字幕：没有确认的中文字幕时检查画面；已有繁体字幕的不检查（硬字幕多半也是繁体）。
    #    检测到字幕优先于语言判断：命中即放行，不再看图形字幕、文本过少等无法确认语言的轨道
    hard: hs.HardsubResult | None = None
    if hardsub and probed.video is not None and _HANT_LABEL not in confirmed:
        remaining = deadline - clock()
        if remaining <= 0:
            hard = hs.HardsubResult(hs.ERROR, error="检测时间已用尽", transient=True)
        else:
            info = probed.video
            hard = hardsub_func(video_path, info.index, info.width, info.height, info.duration,
                                remaining, ffmpeg=ffmpeg)
        evidence.append(hard.to_dict())
        if hard.status == hs.FOUND:
            return finish(PASS, ["画面检测到内嵌字幕（硬字幕，未识别语言）"])
        if hard.status == hs.ERROR:
            # 硬字幕检测未完成，无论具体原因都不能据此拦截
            transient = True

    # 5. 汇总裁决：没有确认简体时，任何无法确认的来源都转为复核
    reasons: list[str] = []
    if extracted.timed_out:
        transient = True
        reasons.append("检测超时，部分内封字幕未能分析")
    if image_streams:
        hints = {lang.tag_hint(s.language, s.title) for s in image_streams}
        note = "，其中有标注为简体的轨道" if hints & {lang.ZH_HANS, lang.ZH_MIXED} else ""
        codecs = "、".join(sorted({s.codec_name for s in image_streams}))
        reasons.append(f"存在 {len(image_streams)} 条图形字幕轨（{codecs}）{note}，需要 OCR，当前版本不支持")
    if unknown_streams:
        codecs = "、".join(sorted({s.codec_name or "未知编码" for s in unknown_streams}))
        reasons.append(f"存在无法分析的字幕轨（{codecs}）")
    reasons.extend(uncertain)
    if reasons:
        if hard is not None and hard.status in _HARD_NOTES:
            reasons.append(_HARD_NOTES[hard.status])
        elif hard is not None and hard.status == hs.ERROR:
            reasons.append(f"硬字幕检测未完成：{hard.error}")
        return finish(REVIEW, reasons)
    if not confirmed:
        if hard is None:
            return finish(REVIEW, ["未发现任何字幕，可能为内嵌硬字幕"])
        if hard.status == hs.NONE:
            return finish(BLOCK, ["没有任何字幕，画面也未检测到硬字幕"])
        if hard.status == hs.UNSURE:
            return finish(REVIEW, ["没有任何字幕，画面疑似有文字但不足以确认为硬字幕"])
        return finish(REVIEW, [f"没有任何字幕，硬字幕检测未完成：{hard.error}"])
    labels = "、".join(dict.fromkeys(confirmed))
    if hard is not None and hard.status == hs.UNSURE:
        return finish(REVIEW, [f"仅检测到{labels}字幕", _HARD_NOTES[hs.UNSURE]])
    if hard is not None and hard.status == hs.ERROR:
        return finish(REVIEW, [f"仅检测到{labels}字幕", f"硬字幕检测未完成：{hard.error}"])
    return finish(BLOCK, [f"仅检测到{labels}字幕"])
