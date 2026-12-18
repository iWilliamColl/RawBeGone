"""检测画面内嵌字幕（硬字幕）。

本模块不依赖 MoviePilot 宿主，也不依赖第三方库。

原理：用 ffmpeg 在影片中段均匀抽取若干关键帧，只取画面底部条带，缩放为灰度图；
统计每一行的「强水平边缘」密度。对白字幕是一行笔画密集的文字，会在**同一高度**
反复出现；普通画面细节的高密度区域位置分散。据此判断是否存在硬字幕。

只判断「有没有」，不识别文字语言，也不区分简繁。

抽帧方式：
- 跳转抽帧（默认）：每个时间点单独跳转，速度快；
- 顺序抽帧（回退）：部分文件的解码参数只写在片头，跳转后解出坏帧（ffmpeg 报解码错误），
  此时改为从头顺序读取、只解码关键帧。需要读完整个文件，较慢。
"""

from __future__ import annotations

import math
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .subtitles import find_ffmpeg

# 结果
FOUND = "found"  # 检测到硬字幕
NONE = "none"  # 未检测到硬字幕
UNSURE = "unsure"  # 有迹象但不足以确认
ERROR = "error"  # 无法完成检测（工具缺失、超时、坏帧过多、缺少尺寸或片长），一律视为临时

# 抽帧参数
SAMPLE_COUNT = 16  # 抽取帧数
SAMPLE_START = 0.2  # 抽帧区间起点（占片长比例），避开片头
SAMPLE_END = 0.8  # 抽帧区间终点，避开片尾
STRIP_WIDTH = 640  # 缩放后宽度（像素）
STRIP_FRACTION = 0.25  # 取画面底部的比例

# 判定参数（依据 2026-12-16 真实样本原型确定，后续按观察记录调整）
EDGE_DELTA = 35  # 相邻像素亮度差达到该值视为强边缘
COLUMN_MARGIN = 0.2  # 左右各忽略的宽度比例（对白字幕居中）
BAND_DIVISOR = 7  # 文字带高度 = 条带高度 / 该值
MIN_DENSITY = 0.06  # 文字带内强边缘密度下限
MIN_CONTRAST = 0.04  # 文字带密度需高出带外密度的差值
MIN_BAND_POSITION = 0.3  # 文字带起点需位于条带上方该比例以下（排除画面中部细节）
FOUND_MIN_HITS = 4  # 判定为硬字幕所需的同位置命中帧数下限
FOUND_RATIO = 0.25  # 且命中帧数不少于有效帧的该比例
NONE_MAX_HITS = 1  # 同位置命中不超过该帧数视为没有硬字幕
MIN_VALID_FRAMES = 8  # 有效帧少于该数时无法判断
EARLY_STOP_HITS = 6  # 跳转抽帧时同位置命中达到该数即提前结束
PROBE_BAD_LIMIT = 2  # 跳转抽帧前 4 帧中坏帧达到该数时改用顺序抽帧

_DECODE_ERROR_MARKS = ("error while decoding", "concealing", "decode_slice_header error", "no frame!")


@dataclass
class FrameScore:
    """单帧底部条带中最像文字的一行带。"""

    position: int  # 文字带起始行
    density: float  # 文字带内强边缘密度
    rest: float  # 带外强边缘密度
    height: int  # 条带高度

    @property
    def is_hit(self) -> bool:
        """该帧是否出现位置合理、足够突出的文字带。"""
        return (self.density >= MIN_DENSITY
                and self.density - self.rest >= MIN_CONTRAST
                and self.position >= self.height * MIN_BAND_POSITION)


@dataclass
class HardsubResult:
    """硬字幕检测结果。transient 为 True 表示受超时、工具缺失等临时因素影响。"""

    status: str
    valid: int = 0
    hits: int = 0
    band: int | None = None
    height: int = 0
    method: str = ""
    error: str = ""
    transient: bool = False
    scores: list[FrameScore] = field(default_factory=list, repr=False)

    def to_dict(self) -> dict[str, Any]:
        """转换为可序列化的证据字典。"""
        data: dict[str, Any] = {"source": "hardsub", "result": self.status, "valid": self.valid,
                                "hits": self.hits, "method": self.method}
        if self.band is not None and self.height:
            data["band"] = round(self.band / self.height, 2)
        if self.error:
            data["error"] = self.error
        return data


def strip_geometry(width: int, height: int) -> tuple[int, int]:
    """返回 (缩放后高度, 底部条带高度)，均为偶数。"""
    scaled = max(2, round(STRIP_WIDTH * height / width / 2) * 2)
    strip = max(2, int(scaled * STRIP_FRACTION / 2) * 2)
    return scaled, strip


def score_frame(pixels: bytes, width: int, height: int) -> FrameScore:
    """计算单帧灰度条带的文字带位置与密度。"""
    c0, c1 = int(width * COLUMN_MARGIN), int(width * (1 - COLUMN_MARGIN))
    span = max(1, c1 - c0 - 1)
    rows: list[float] = []
    for y in range(height):
        row = pixels[y * width + c0:y * width + c1]
        edges = sum(1 for a, b in zip(row, row[1:]) if abs(a - b) >= EDGE_DELTA)
        rows.append(edges / span)
    win = max(6, height // BAND_DIVISOR)
    if win >= height:
        win = height
    total = sum(rows)
    best_pos, best_sum = 0, -1.0
    current = sum(rows[:win])
    for pos in range(0, height - win + 1):
        if pos:
            current += rows[pos + win - 1] - rows[pos - 1]
        if current > best_sum:
            best_pos, best_sum = pos, current
    others = height - win
    rest = (total - best_sum) / others if others else 0.0
    return FrameScore(best_pos, best_sum / win, rest, height)


def largest_cluster(scores: list[FrameScore]) -> tuple[int, int | None]:
    """返回命中帧中位置相近（容差随条带高度）的最大一组的帧数与位置。"""
    positions = sorted(s.position for s in scores if s.is_hit)
    if not positions:
        return 0, None
    tol = max(2, scores[0].height // 40)
    best, best_pos = 0, None
    for p in positions:
        count = sum(1 for q in positions if abs(q - p) <= tol)
        if count > best:
            best, best_pos = count, p
    return best, best_pos


def classify(scores: list[FrameScore], method: str = "") -> HardsubResult:
    """根据有效帧评分给出结论。"""
    valid = len(scores)
    hits, band = largest_cluster(scores)
    height = scores[0].height if scores else 0
    base = {"valid": valid, "hits": hits, "band": band, "height": height, "method": method, "scores": scores}
    if hits >= max(FOUND_MIN_HITS, math.ceil(valid * FOUND_RATIO)) and (
            valid >= MIN_VALID_FRAMES or hits >= EARLY_STOP_HITS):
        return HardsubResult(FOUND, **base)
    if valid < MIN_VALID_FRAMES:
        return HardsubResult(ERROR, error=f"有效画面仅 {valid} 帧", transient=True, **base)
    if hits <= NONE_MAX_HITS:
        return HardsubResult(NONE, **base)
    return HardsubResult(UNSURE, **base)


def sample_times(duration: float, count: int = SAMPLE_COUNT) -> list[float]:
    """生成抽帧时间点，按交错顺序排列，便于提前结束时样本仍分布均匀。"""
    if duration <= 0 or count <= 0:
        return []
    if count == 1:
        return [duration * (SAMPLE_START + SAMPLE_END) / 2]
    times = [duration * (SAMPLE_START + (SAMPLE_END - SAMPLE_START) * i / (count - 1)) for i in range(count)]
    order: list[int] = []
    step = count
    while step >= 1:
        for i in range(0, count, step):
            if i not in order:
                order.append(i)
        step //= 2
    order.extend(i for i in range(count) if i not in order)
    return [times[i] for i in order]


def _filter(width: int, height: int) -> str:
    scaled, strip = strip_geometry(width, height)
    return f"scale={STRIP_WIDTH}:{scaled},crop={STRIP_WIDTH}:{strip}:0:{scaled - strip},format=gray"


def _has_decode_error(stderr: bytes) -> bool:
    text = stderr.decode("utf-8", "replace").lower()
    return any(mark in text for mark in _DECODE_ERROR_MARKS)


def seek_command(binary: str, path: Path, stream_index: int, at: float, vfilter: str) -> list[str]:
    """跳转到指定时间点，抽取一个关键帧的底部灰度条带。"""
    return [binary, "-nostdin", "-v", "error", "-skip_frame", "nokey", "-ss", f"{at:.3f}",
            "-i", f"file:{path}", "-map", f"0:{stream_index}", "-frames:v", "1",
            "-vf", vfilter, "-f", "rawvideo", "-"]


def sequential_command(binary: str, path: Path, stream_index: int, duration: float, vfilter: str,
                       count: int = SAMPLE_COUNT) -> list[str]:
    """从头顺序读取，只解码关键帧，在抽帧区间内按间隔选出约 count 帧。"""
    t0, t1 = duration * SAMPLE_START, duration * SAMPLE_END
    step = max(1.0, (t1 - t0) / max(1, count))
    select = (f"select='between(t\\,{t0:.3f}\\,{t1:.3f})"
              f"*(isnan(prev_selected_t)+gte(t-prev_selected_t\\,{step:.3f}))'")
    return [binary, "-nostdin", "-v", "error", "-skip_frame", "nokey", "-i", f"file:{path}",
            "-map", f"0:{stream_index}", "-vf", f"{select},{vfilter}", "-fps_mode", "passthrough",
            "-frames:v", str(count + 2), "-f", "rawvideo", "-"]


def detect_hardsub(
    path: Path,
    stream_index: int,
    width: int,
    height: int,
    duration: float,
    timeout: float,
    *,
    ffmpeg: str = "",
    runner: Callable[..., Any] = subprocess.run,
    clock: Callable[[], float] = time.monotonic,
) -> HardsubResult:
    """检测视频是否带有画面内嵌字幕。

    :param stream_index: 主视频流在容器内的序号
    :param width: 主视频宽度（像素）
    :param height: 主视频高度（像素）
    :param duration: 片长（秒）
    :param timeout: 本步骤可用的时间（秒）
    """
    if width <= 0 or height <= 0 or duration <= 0:
        return HardsubResult(ERROR, error="缺少视频尺寸或片长", transient=True)
    binary = find_ffmpeg(ffmpeg)
    if not binary:
        return HardsubResult(ERROR, error="未找到 ffmpeg 命令", transient=True)
    deadline = clock() + timeout
    vfilter = _filter(width, height)
    _, strip = strip_geometry(width, height)
    frame_bytes = STRIP_WIDTH * strip

    scores: list[FrameScore] = []
    bad = 0
    tried = 0
    for at in sample_times(duration):
        remaining = deadline - clock()
        if remaining <= 0:
            break
        tried += 1
        try:
            done = runner(seek_command(binary, path, stream_index, at, vfilter), capture_output=True,
                          timeout=remaining, check=False)
        except subprocess.TimeoutExpired:
            break
        except OSError as err:
            return HardsubResult(ERROR, error=f"ffmpeg 无法运行：{err}", transient=True)
        data = done.stdout or b""
        if done.returncode != 0 or len(data) < frame_bytes or _has_decode_error(done.stderr or b""):
            bad += 1
            if tried <= 4 and bad >= PROBE_BAD_LIMIT:
                return _detect_sequential(binary, path, stream_index, duration, vfilter, strip,
                                          deadline, runner, clock)
            continue
        scores.append(score_frame(data[:frame_bytes], STRIP_WIDTH, strip))
        if largest_cluster(scores)[0] >= EARLY_STOP_HITS:
            break
    result = classify(scores, "seek")
    if result.status == ERROR and tried < SAMPLE_COUNT and not result.error.startswith("ffmpeg"):
        result.error = f"检测超时，仅分析 {len(scores)} 帧"
    return result


def _detect_sequential(binary: str, path: Path, stream_index: int, duration: float, vfilter: str,
                       strip: int, deadline: float, runner: Callable[..., Any],
                       clock: Callable[[], float]) -> HardsubResult:
    """跳转抽帧出现坏帧时，从头顺序读取关键帧。"""
    remaining = deadline - clock()
    if remaining <= 1:
        return HardsubResult(ERROR, method="sequential", error="跳转抽帧出现坏帧，剩余时间不足以顺序读取",
                             transient=True)
    try:
        done = runner(sequential_command(binary, path, stream_index, duration, vfilter), capture_output=True,
                      timeout=remaining, check=False)
    except subprocess.TimeoutExpired:
        return HardsubResult(ERROR, method="sequential", error="顺序读取关键帧超时", transient=True)
    except OSError as err:
        return HardsubResult(ERROR, method="sequential", error=f"ffmpeg 无法运行：{err}", transient=True)
    data = done.stdout or b""
    frame_bytes = STRIP_WIDTH * strip
    if done.returncode != 0 and not data:
        detail = (done.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        return HardsubResult(ERROR, method="sequential",
                             error=f"ffmpeg 读取失败：{(detail[-1] if detail else done.returncode)}"[:200],
                             transient=True)
    scores = [score_frame(data[i:i + frame_bytes], STRIP_WIDTH, strip)
              for i in range(0, len(data) - frame_bytes + 1, frame_bytes)]
    return classify(scores[:SAMPLE_COUNT], "sequential")
