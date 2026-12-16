"""外挂字幕匹配、字幕文件读取与清洗、内封文本字幕提取。

本模块不依赖 MoviePilot 宿主。ffmpeg 通过 subprocess 调用并限定超时，
提取结果写入临时目录后读取，不修改源视频。
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .lang import common_hanzi_score

# 参与文本分析的外挂字幕扩展名
EXTERNAL_SUB_EXTS: frozenset[str] = frozenset({"ass", "ssa", "srt"})
# 读取外挂字幕的字节上限
MAX_READ_BYTES = 4 * 1024 * 1024
# 单个视频最多分析的外挂字幕数量
MAX_EXTERNAL = 12
# 内封字幕最多提取的时长（秒），只需要足够的对白即可判断，避免读完整部影片
DEFAULT_EXTRACT_SECONDS = 1800
# 单次最多提取的内封文本轨数量
MAX_EMBEDDED = 8

# 视为特效/招牌/歌词等非对白的样式或角色名关键词
_SKIP_STYLE_TOKENS = frozenset({
    "sign", "signs", "op", "ed", "opening", "ending", "title", "titles", "staff",
    "song", "songs", "lyric", "lyrics", "karaoke", "kara", "logo", "credit",
    "credits", "note", "notes", "screen", "insert", "fx", "effect", "eyecatch",
})
_SKIP_STYLE_WORDS = ("注释", "片头", "片尾", "歌词", "标题", "制作", "字幕组", "招牌", "特效",
                     "註釋", "片頭", "歌詞", "標題", "製作", "字幕組", "說明", "说明", "staff")
_ASS_TAG = re.compile(r"\{[^}]*\}")
_ASS_DRAWING = re.compile(r"\\p[1-9]")
_HTML_TAG = re.compile(r"</?[a-zA-Z][^>]*>")
_SRT_TIME = re.compile(r"\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}\s*-->")


# ---------------------------------------------------------------------------
# 外挂字幕匹配
# ---------------------------------------------------------------------------

def _stem_matches(name: str, stem: str) -> bool:
    """文件名是否以视频主名开头，且紧随其后的是分隔符（避免 EP01 误配 EP010）。"""
    lower_name = name.lower()
    lower_stem = stem.lower()
    if not lower_name.startswith(lower_stem):
        return False
    rest = lower_name[len(lower_stem):]
    return not rest or not rest[0].isalnum()


def find_external_subtitles(video_path: Path) -> list[Path]:
    """在视频所在目录查找文件名以视频主名开头的 ass/ssa/srt 字幕。"""
    directory = video_path.parent
    stem = video_path.stem
    found: list[Path] = []
    try:
        entries = sorted(directory.iterdir())
    except OSError:
        return found
    for entry in entries:
        if entry == video_path:
            continue
        suffix = entry.suffix.lower().lstrip(".")
        if suffix not in EXTERNAL_SUB_EXTS:
            continue
        if not _stem_matches(entry.name, stem):
            continue
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        found.append(entry)
        if len(found) >= MAX_EXTERNAL:
            break
    return found


def find_main_video(attachment: Path, video_exts: Iterable[str]) -> Path | None:
    """为字幕、音轨等附件在同目录查找主视频：附件名以视频主名开头，取主名最长者。"""
    exts = {ext.lower().lstrip(".") for ext in video_exts}
    best: Path | None = None
    try:
        entries = list(attachment.parent.iterdir())
    except OSError:
        return None
    for entry in entries:
        if entry == attachment or entry.suffix.lower().lstrip(".") not in exts:
            continue
        if not _stem_matches(attachment.name, entry.stem):
            continue
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        if best is None or len(entry.stem) > len(best.stem):
            best = entry
    return best


# ---------------------------------------------------------------------------
# 字幕文件读取
# ---------------------------------------------------------------------------

def _decode(data: bytes, encoding: str, truncated: bool) -> str | None:
    """严格解码；被截断的数据允许末尾残缺的多字节字符。"""
    try:
        return data.decode(encoding)
    except UnicodeDecodeError as err:
        if truncated and err.start >= len(data) - 4:
            try:
                return data[:err.start].decode(encoding)
            except UnicodeDecodeError:
                return None
        return None


def decode_subtitle_bytes(data: bytes, truncated: bool = False) -> tuple[str, str]:
    """按 BOM、UTF-8、GB18030、Big5 的顺序解码字幕字节，返回 (文本, 编码)。

    GB18030 能「成功」解码多数 Big5 字节（反之亦然），两者都能解码时按常用汉字得分择优。
    """
    if data.startswith(b"\xef\xbb\xbf"):
        text = _decode(data[3:], "utf-8", truncated)
        if text is not None:
            return text, "utf-8-sig"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        body = data
        if truncated and len(body) % 2:
            body = body[:-1]
        text = _decode(body, "utf-16", truncated)
        if text is not None:
            return text, "utf-16"
    text = _decode(data, "utf-8", truncated)
    if text is not None:
        return text, "utf-8"
    candidates = []
    for encoding in ("gb18030", "big5"):
        decoded = _decode(data, encoding, truncated)
        if decoded is not None:
            candidates.append((common_hanzi_score(decoded), encoding == "gb18030", decoded, encoding))
    if candidates:
        candidates.sort(reverse=True)
        _, _, decoded, encoding = candidates[0]
        return decoded, encoding
    return data.decode("utf-8", errors="replace"), "utf-8-replace"


def read_subtitle_file(path: Path, max_bytes: int = MAX_READ_BYTES) -> tuple[str, str]:
    """读取字幕文件（最多 max_bytes 字节），返回 (文本, 编码)。"""
    with open(path, "rb") as handle:
        data = handle.read(max_bytes + 1)
    truncated = len(data) > max_bytes
    if truncated:
        data = data[:max_bytes]
    return decode_subtitle_bytes(data, truncated)


# ---------------------------------------------------------------------------
# 字幕清洗
# ---------------------------------------------------------------------------

def _is_effect_style(style: str, actor: str = "") -> bool:
    """样式名或角色名是否表明这是特效、招牌、歌词或制作信息。

    样式名同时匹配英文关键词与中文关键词；角色名可能是人名（例如 Ed），只匹配中文关键词。
    """
    style_lower = (style or "").lower()
    tokens = {tok for tok in re.split(r"[^a-z0-9]+", style_lower) if tok}
    if tokens & _SKIP_STYLE_TOKENS:
        return True
    for name in (style_lower, (actor or "").lower()):
        if name and any(word in name for word in _SKIP_STYLE_WORDS):
            return True
    return False


def _clean_ass_text(text: str) -> list[str]:
    """去除 ASS 覆盖标签与换行符，返回拆分后的文本行。"""
    if _ASS_DRAWING.search(text):
        return []
    text = _ASS_TAG.sub("", text)
    text = text.replace("\\h", " ")
    parts = re.split(r"\\[Nn]", text)
    return [part.strip() for part in parts if part.strip()]


def parse_ass(text: str) -> list[str]:
    """只取 [Events] 段 Dialogue 行的 Text 字段，排除特效/招牌/歌词等样式。"""
    lines: list[str] = []
    in_events = False
    fields = ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"]
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            in_events = line.lower() == "[events]"
            continue
        if not in_events:
            continue
        lower = line.lower()
        if lower.startswith("format:"):
            fields = [f.strip().lower() for f in line.split(":", 1)[1].split(",")]
            continue
        if not lower.startswith("dialogue:"):
            continue
        values = line.split(":", 1)[1].split(",", len(fields) - 1)
        if len(values) < len(fields):
            continue
        record = dict(zip(fields, values, strict=True))
        if _is_effect_style(record.get("style", "").strip(), record.get("name", "").strip()):
            continue
        lines.extend(_clean_ass_text(record.get("text", "")))
    return lines


def parse_srt(text: str) -> list[str]:
    """去除 SRT/WebVTT 的序号、时间轴与 HTML/ASS 标签，返回对白行。"""
    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.strip().lstrip("﻿")
        if not line or line.isdigit() or _SRT_TIME.search(line) or line.upper().startswith("WEBVTT"):
            continue
        line = _ASS_TAG.sub("", _HTML_TAG.sub("", line)).replace("\\N", " ").replace("\\h", " ").strip()
        if line:
            lines.append(line)
    return lines


def parse_subtitle_text(text: str, fmt: str = "") -> list[str]:
    """按格式清洗字幕文本；格式未知时根据内容自动判断 ASS 或 SRT。"""
    fmt = fmt.lower().lstrip(".")
    if fmt in ("ass", "ssa") or (not fmt and re.search(r"^\s*\[events\]", text, re.IGNORECASE | re.MULTILINE)):
        return parse_ass(text)
    return parse_srt(text)


# ---------------------------------------------------------------------------
# 内封文本字幕提取
# ---------------------------------------------------------------------------

@dataclass
class ExtractResult:
    """内封字幕提取结果：texts 以流序号为键保存清洗后的对白行。"""

    texts: dict[int, list[str]] = field(default_factory=dict)
    errors: dict[int, str] = field(default_factory=dict)
    timed_out: bool = False
    error: str = ""


def find_ffmpeg(configured: str = "") -> str:
    """返回 ffmpeg 可执行文件路径；找不到时返回空字符串。"""
    for candidate in (configured, "ffmpeg"):
        if candidate:
            path = shutil.which(candidate)
            if path:
                return path
    return ""


def _output_format(codec: str) -> str:
    """ASS/SSA 轨输出为 ass 以保留样式信息，其余文本轨统一转为 srt。"""
    return "ass" if codec in ("ass", "ssa") else "srt"


def build_extract_command(binary: str, video: Path, streams: list[tuple[int, str]], workdir: Path,
                          max_seconds: int) -> tuple[list[str], dict[int, Path]]:
    """生成一次读取、同时导出多条字幕流的 ffmpeg 命令。"""
    command = [binary, "-nostdin", "-hide_banner", "-v", "error", "-y", "-i", f"file:{video}"]
    outputs: dict[int, Path] = {}
    for index, codec in streams:
        fmt = _output_format(codec)
        out = workdir / f"s{index}.{fmt}"
        outputs[index] = out
        command += ["-map", f"0:{index}"]
        if max_seconds > 0:
            command += ["-t", str(max_seconds)]
        command += ["-f", fmt, f"file:{out}"]
    return command, outputs


def _run(runner: Callable[..., Any], command: list[str], timeout: float) -> tuple[bool, str]:
    """执行命令，返回 (是否成功, 错误信息)；超时抛出 TimeoutExpired。"""
    try:
        completed = runner(command, capture_output=True, timeout=timeout, check=False)
    except OSError as err:
        return False, f"ffmpeg 无法运行：{err}"
    if completed.returncode != 0:
        stderr = completed.stderr or b""
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        detail = stderr.strip().splitlines()
        return False, (detail[-1] if detail else f"返回码 {completed.returncode}")[:200]
    return True, ""


def extract_embedded_texts(
    video: Path,
    streams: list[tuple[int, str]],
    timeout: float,
    ffmpeg: str = "",
    max_seconds: int = DEFAULT_EXTRACT_SECONDS,
    runner: Callable[..., Any] = subprocess.run,
    clock: Callable[[], float] | None = None,
) -> ExtractResult:
    """提取内封文本字幕并清洗为对白行。

    先用一次 ffmpeg 调用导出全部文本轨（只读一遍视频）；失败时在剩余时间内逐条重试。

    :param video: 本地视频路径
    :param streams: (流序号, 编码名) 列表
    :param timeout: 可用时间预算（秒）
    :param max_seconds: 每条字幕最多提取的影片时长（秒），0 表示不限制
    """
    now = clock or time.monotonic
    deadline = now() + timeout
    result = ExtractResult()
    streams = streams[:MAX_EMBEDDED]
    if not streams:
        return result
    binary = find_ffmpeg(ffmpeg)
    if not binary:
        result.error = "未找到 ffmpeg 命令"
        return result

    with tempfile.TemporaryDirectory(prefix="rawbegone_") as tmp:
        workdir = Path(tmp)

        def collect(outputs: dict[int, Path]) -> None:
            """读取导出的字幕文件并清洗。"""
            for index, out in outputs.items():
                if index in result.texts:
                    continue
                try:
                    text, _ = read_subtitle_file(out)
                except OSError as err:
                    result.errors[index] = f"读取导出字幕失败：{err}"
                    continue
                result.texts[index] = parse_subtitle_text(text, out.suffix)
                result.errors.pop(index, None)

        remaining = deadline - now()
        if remaining <= 0:
            result.timed_out = True
            return result
        command, outputs = build_extract_command(binary, video, streams, workdir, max_seconds)
        try:
            ok, error = _run(runner, command, remaining)
        except subprocess.TimeoutExpired:
            result.timed_out = True
            return result
        if ok:
            collect(outputs)
            return result

        # 合并提取失败（例如某条轨无法转换）时逐条重试，尽量保留可用结果
        result.error = error
        for index, codec in streams:
            remaining = deadline - now()
            if remaining <= 0:
                result.timed_out = True
                break
            single_dir = workdir / f"single{index}"
            single_dir.mkdir(exist_ok=True)
            command, outputs = build_extract_command(binary, video, [(index, codec)], single_dir, max_seconds)
            try:
                ok, err = _run(runner, command, remaining)
            except subprocess.TimeoutExpired:
                result.timed_out = True
                break
            if ok:
                collect(outputs)
            else:
                result.errors[index] = err
        if result.texts:
            result.error = ""
    return result
