"""调用 ffprobe 读取视频容器内的字幕流。

本模块不依赖 MoviePilot 宿主。ffprobe 通过 subprocess 调用，文件路径加 ``file:`` 前缀，
避免文件名被当作命令参数或其他协议（与官方 LibraryIntegrity 插件一致）。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# 文本字幕编码：可直接提取文字做简繁分析
TEXT_CODECS: frozenset[str] = frozenset({
    "subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text", "microdvd",
    "subviewer", "subviewer1", "sami", "realtext", "jacosub", "mpl2", "pjs",
    "stl", "vplayer", "ttml",
})
# 图形字幕编码：需要 OCR 才能判断语言
IMAGE_CODECS: frozenset[str] = frozenset({
    "hdmv_pgs_subtitle", "pgssub", "dvd_subtitle", "dvdsub", "dvb_subtitle",
    "dvbsub", "xsub",
})

KIND_TEXT = "text"
KIND_IMAGE = "image"
KIND_UNKNOWN = "unknown"

# 读取失败类别
ERROR_MISSING = "missing"
ERROR_TIMEOUT = "timeout"
ERROR_FAILED = "failed"


@dataclass
class SubtitleStream:
    """一条内封字幕流的关键属性。"""

    index: int
    codec_name: str = ""
    language: str = ""
    title: str = ""
    default: bool = False
    forced: bool = False
    kind: str = KIND_UNKNOWN

    @property
    def is_text(self) -> bool:
        """是否为可提取文字的文本字幕。"""
        return self.kind == KIND_TEXT

    @property
    def is_image(self) -> bool:
        """是否为需要 OCR 的图形字幕。"""
        return self.kind == KIND_IMAGE

    def to_dict(self) -> dict[str, Any]:
        """转换为可序列化的字典。"""
        return {
            "index": self.index,
            "codec": self.codec_name,
            "language": self.language,
            "title": self.title,
            "default": self.default,
            "forced": self.forced,
            "kind": self.kind,
        }


@dataclass
class VideoInfo:
    """主视频流（排除封面图）的序号、尺寸与片长。"""

    index: int
    width: int
    height: int
    duration: float = 0.0


@dataclass
class ProbeResult:
    """ffprobe 读取结果；ok 为 False 时 error_kind 区分缺失、超时与失败。"""

    ok: bool
    streams: list[SubtitleStream] = field(default_factory=list)
    error: str = ""
    error_kind: str = ""
    video: VideoInfo | None = None


def codec_kind(codec_name: str) -> str:
    """按编码名称判断字幕属于文本、图形还是未知类型。"""
    name = (codec_name or "").lower()
    if name in TEXT_CODECS:
        return KIND_TEXT
    if name in IMAGE_CODECS:
        return KIND_IMAGE
    return KIND_UNKNOWN


def find_ffprobe(configured: str = "") -> str:
    """返回 ffprobe 可执行文件路径；找不到时返回空字符串。"""
    for candidate in (configured, "ffprobe"):
        if candidate:
            path = shutil.which(candidate)
            if path:
                return path
    return ""


def parse_streams(payload: dict[str, Any]) -> list[SubtitleStream]:
    """解析 ``ffprobe -show_streams -print_format json`` 输出中的字幕流。"""
    result: list[SubtitleStream] = []
    for stream in payload.get("streams") or []:
        if not isinstance(stream, dict):
            continue
        if stream.get("codec_type") not in (None, "subtitle"):  # 只取字幕流
            continue
        try:
            index = int(stream.get("index"))
        except (TypeError, ValueError):
            continue
        tags = {str(k).lower(): v for k, v in (stream.get("tags") or {}).items()}
        disposition = stream.get("disposition") or {}
        codec = str(stream.get("codec_name") or "").lower()
        result.append(SubtitleStream(
            index=index,
            codec_name=codec,
            language=str(tags.get("language") or "").strip(),
            title=str(tags.get("title") or tags.get("handler_name") or "").strip(),
            default=bool(disposition.get("default")),
            forced=bool(disposition.get("forced")),
            kind=codec_kind(codec),
        ))
    return result


def _to_float(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if number > 0 else 0.0


def parse_video(payload: dict[str, Any]) -> VideoInfo | None:
    """取第一条非封面图的视频流；片长优先用容器时长。"""
    duration = _to_float((payload.get("format") or {}).get("duration"))
    for stream in payload.get("streams") or []:
        if not isinstance(stream, dict) or stream.get("codec_type") != "video":
            continue
        if (stream.get("disposition") or {}).get("attached_pic"):
            continue
        try:
            index, width, height = int(stream.get("index")), int(stream.get("width")), int(stream.get("height"))
        except (TypeError, ValueError):
            continue
        if width <= 0 or height <= 0:
            continue
        return VideoInfo(index, width, height, duration or _to_float(stream.get("duration")))
    return None


def build_command(binary: str, path: Path) -> list[str]:
    """生成读取全部流信息与容器时长的 ffprobe 命令（不解码画面）。"""
    return [binary, "-v", "error", "-print_format", "json", "-show_streams", "-show_format",
            f"file:{path}"]


def probe_subtitles(
    path: Path,
    timeout: float,
    ffprobe: str = "",
    runner: Callable[..., Any] = subprocess.run,
) -> ProbeResult:
    """读取视频内封字幕流。

    :param path: 本地视频路径
    :param timeout: 超时秒数
    :param ffprobe: 指定的 ffprobe 路径，留空时从 PATH 查找
    :param runner: subprocess.run 兼容的调用函数，便于测试替换
    """
    binary = find_ffprobe(ffprobe)
    if not binary:
        return ProbeResult(False, error="未找到 ffprobe 命令", error_kind=ERROR_MISSING)
    if timeout <= 0:
        return ProbeResult(False, error="检测时间已用尽", error_kind=ERROR_TIMEOUT)
    try:
        completed = runner(
            build_command(binary, path),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return ProbeResult(False, error=f"ffprobe 超过 {timeout:.0f} 秒未完成", error_kind=ERROR_TIMEOUT)
    except OSError as err:
        return ProbeResult(False, error=f"ffprobe 无法运行：{err}", error_kind=ERROR_FAILED)
    if completed.returncode != 0:
        detail = (completed.stderr or "").strip().splitlines()
        message = detail[-1] if detail else f"返回码 {completed.returncode}"
        return ProbeResult(False, error=f"ffprobe 读取失败：{message[:200]}", error_kind=ERROR_FAILED)
    try:
        payload = json.loads(completed.stdout or "{}")
    except ValueError as err:
        return ProbeResult(False, error=f"ffprobe 输出无法解析：{err}", error_kind=ERROR_FAILED)
    if not isinstance(payload, dict):
        return ProbeResult(False, error="ffprobe 输出格式异常", error_kind=ERROR_FAILED)
    return ProbeResult(True, streams=parse_streams(payload), video=parse_video(payload))
