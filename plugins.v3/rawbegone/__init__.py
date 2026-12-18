"""生肉退散：整理入库前检测中文字幕，生肉拦截、熟肉放行。

只有本文件依赖 MoviePilot 宿主；检测逻辑位于同目录的 probe / subtitles / lang / detector / store
模块，均不导入宿主代码。
"""

from __future__ import annotations

import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

from app import schemas
from app.schemas.types import ChainEventType, MessageType
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase

from .detector import (
    BLOCK,
    PASS,
    REVIEW,
    SKIP,
    VERDICT_LABELS,
    VIDEO_EXTS,
    Verdict,
    detect,
    is_video,
)
from .store import Store, file_fingerprint
from .subtitles import find_main_video

MODE_OFF = "off"
MODE_OBSERVE = "observe"
MODE_ENFORCE = "enforce"
MODES = (MODE_OFF, MODE_OBSERVE, MODE_ENFORCE)
MODE_LABELS = {MODE_OFF: "关闭", MODE_OBSERVE: "观察模式", MODE_ENFORCE: "强制模式"}

# 链式事件优先级：数值小者先执行，本插件最后执行以便最终裁决
EVENT_PRIORITY = 90
# 通知静默窗口（秒）：该时间内没有新检测结果才发送汇总
NOTIFY_QUIET_SECONDS = 120
NOTIFY_JOB_ID = "notify_flush"
NOTIFY_TITLE = "🍖 生肉退散 · 字幕检测报告"
# 受超时等临时因素影响的裁决只在内存中保留（秒），供同一批附件复用，之后重新检测
TRANSIENT_TTL_SECONDS = 600

# 原始语言为中文的 TMDB 语言代码
CHINESE_ORIGINAL_LANGUAGES = frozenset({"zh", "cn", "yue", "zh-cn", "zh-tw", "zh-hk", "chi", "zho", "cmn"})
# 宿主会在失败提示中拼接原因，避免与宿主固定提示混淆的词语
_RESERVED_WORDS = {"目标文件": "目的文件", "媒体信息": "媒体资料", "识别失败": "判定失败", "不覆盖": "不替换"}

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "mode": MODE_OBSERVE,
    "media_types": ["电视剧"],
    "categories": "",
    "exempt_chinese_original": True,
    "review_action": "block",
    "timeout": 60,
    "hardsub": True,
    "notify": False,
}
# 检测规则版本：规则变化后旧缓存失效，重新检测
DETECTOR_VERSION = 3


def _sanitize_reason(text: str) -> str:
    """替换宿主保留词语并限制长度。"""
    for word, replacement in _RESERVED_WORDS.items():
        text = text.replace(word, replacement)
    return text[:200]


def _parse_categories(value: Any) -> list[str]:
    """解析逗号分隔的二级分类（兼容中文逗号与换行）。"""
    if isinstance(value, list):
        items = value
    else:
        items = str(value or "").replace("，", ",").replace("\n", ",").split(",")
    return [str(item).strip() for item in items if str(item).strip()]


def _season_episode(meta: Any, mediainfo: Any) -> tuple[int | None, str]:
    """返回 (季号, 「S01E02」样式的季集文字)。"""
    season = getattr(meta, "begin_season", None)
    if season is None:
        season = getattr(mediainfo, "season", None)
    episode = getattr(meta, "begin_episode", None)
    end_episode = getattr(meta, "end_episode", None)
    text = ""
    if isinstance(season, int):
        text += f"S{season:02d}"
    if isinstance(episode, int):
        text += f"E{episode:02d}"
        if isinstance(end_episode, int) and end_episode != episode:
            text += f"-E{end_episode:02d}"
    return (season if isinstance(season, int) else None), text


def _evidence_summary(verdict: Verdict, limit: int = 6) -> list[str]:
    """把证据压缩为简短文字，便于在详情页展示。"""
    labels = {"zh-hans": "简体", "zh-hant": "繁体", "zh-mixed": "简繁双语", "non-chinese": "非中文",
              "insufficient": "文本过少", "unanalyzed": "未分析", "error": "失败"}
    summary = []
    for item in verdict.evidence[:limit]:
        if isinstance(item, str):  # 缓存中已经是压缩后的文字
            summary.append(item)
            continue
        source = item.get("source")
        result = labels.get(str(item.get("result")), str(item.get("result") or ""))
        if source == "external":
            summary.append(f"外挂 {item.get('file')}：{result}")
        elif source == "embedded":
            tag = "/".join(str(x) for x in (item.get("language"), item.get("title")) if x)
            summary.append(f"内封#{item.get('index')} {item.get('codec')}{f'（{tag}）' if tag else ''}：{result}")
        elif source == "ffprobe":
            summary.append(f"ffprobe：{item.get('error')}")
        elif source == "hardsub":
            status = {"found": "检测到", "none": "未检测到", "unsure": "不确定", "error": "未完成"}.get(
                str(item.get("result")), str(item.get("result") or ""))
            detail = f"同位置 {item.get('hits')}/{item.get('valid')} 帧"
            if item.get("error"):
                detail += f"，{item.get('error')}"
            summary.append(f"硬字幕：{status}（{detail}）")
    return summary


class RawBeGone(_PluginBase):
    """整理入库前检测字幕：确认含简体中文字幕则放行，仅有繁体或外语字幕则按设置拦截。"""

    plugin_name = "生肉退散"
    plugin_desc = "生肉退散，熟肉放行！自动检测中文字幕。"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "0.2.0"
    plugin_author = "iWilliamColl"
    author_url = "https://github.com/iWilliamColl"
    plugin_config_prefix = "rawbegone_"
    plugin_order = 30
    auth_level = 1

    def __init__(self) -> None:
        """建立数据存取对象与线程锁；具体配置在 init_plugin 中读取。"""
        super().__init__()
        self._enabled = False
        self._mode = MODE_OBSERVE
        self._media_types: list[str] = ["电视剧"]
        self._categories: list[str] = []
        self._exempt_chinese = True
        self._review_action = "block"
        self._timeout = 60
        self._hardsub = True
        self._notify = False
        self._lock = threading.RLock()
        self._video_locks: dict[str, threading.Lock] = {}
        # 指纹 -> (过期时间, 检测时的 hardsub 开关, 裁决)
        self._transient: dict[str, tuple[float, bool, Verdict]] = {}
        self._pending: dict[tuple[str, int | None], dict[str, dict[str, Any]]] = {}
        self._timer: threading.Timer | None = None
        self._store = Store(self.get_data, self.save_data)

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    def init_plugin(self, config: dict | None = None) -> None:
        """读取配置；可重复调用。"""
        config = {**DEFAULT_CONFIG, **(config or {})}
        self._enabled = bool(config.get("enabled"))
        mode = str(config.get("mode") or MODE_OBSERVE)
        self._mode = mode if mode in MODES else MODE_OBSERVE
        media_types = config.get("media_types")
        if isinstance(media_types, str):
            media_types = _parse_categories(media_types)
        self._media_types = [str(t) for t in (media_types or [])]
        self._categories = _parse_categories(config.get("categories"))
        self._exempt_chinese = bool(config.get("exempt_chinese_original"))
        self._review_action = "pass" if config.get("review_action") == "pass" else "block"
        try:
            timeout = int(config.get("timeout") or 60)
        except (TypeError, ValueError):
            timeout = 60
        self._timeout = min(max(timeout, 10), 600)
        self._hardsub = bool(config.get("hardsub"))
        self._notify = bool(config.get("notify"))
        if not self._notify:
            self._cancel_flush()
            with self._lock:
                self._pending.clear()

    def get_state(self) -> bool:
        """启用且运行模式不是「关闭」时生效。"""
        return self._enabled and self._mode != MODE_OFF

    @staticmethod
    def get_command() -> list[dict[str, Any]]:
        """不注册远程命令。"""
        return []

    def stop_service(self) -> None:
        """取消尚未发送的通知汇总。"""
        self._cancel_flush()
        with self._lock:
            if self._pending:
                logger.info(f"【{self.plugin_name}】插件停止，丢弃 {len(self._pending)} 组未发送的检测汇总")
            self._pending.clear()

    # ------------------------------------------------------------------
    # 配置页与详情页
    # ------------------------------------------------------------------

    def get_form(self) -> tuple[list[dict], dict[str, Any]]:
        """返回配置页面（Vuetify JSON）与默认配置。"""

        def col(md: int, component: dict) -> dict:
            return {"component": "VCol", "props": {"cols": 12, "md": md}, "content": [component]}

        return [
            {
                "component": "VForm",
                "content": [
                    {
                        "component": "VRow",
                        "content": [
                            col(4, {"component": "VSwitch", "props": {"model": "enabled", "label": "启用插件"}}),
                            col(4, {"component": "VSwitch", "props": {"model": "notify", "label": "发送检测汇总通知"}}),
                            col(4, {"component": "VSwitch", "props": {
                                "model": "exempt_chinese_original", "label": "原始语言为中文时跳过"}}),
                            col(4, {"component": "VSwitch", "props": {
                                "model": "hardsub", "label": "检测画面内嵌字幕（硬字幕）",
                                "hint": "没有确认的中文字幕时抽帧检查画面底部，只判断有无，不识别语言",
                                "persistent-hint": True}}),
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            col(4, {"component": "VSelect", "props": {
                                "model": "mode",
                                "label": "运行模式",
                                "items": [
                                    {"title": "关闭", "value": MODE_OFF},
                                    {"title": "观察模式（只记录不拦截）", "value": MODE_OBSERVE},
                                    {"title": "强制模式", "value": MODE_ENFORCE},
                                ],
                            }}),
                            col(4, {"component": "VSelect", "props": {
                                "model": "review_action",
                                "label": "待复核时",
                                "items": [
                                    {"title": "拦截（稳妥）", "value": "block"},
                                    {"title": "放行", "value": "pass"},
                                ],
                            }}),
                            col(4, {"component": "VTextField", "props": {
                                "model": "timeout",
                                "label": "单个视频检测时限（秒）",
                                "type": "number",
                                "placeholder": "60",
                            }}),
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            col(6, {"component": "VSelect", "props": {
                                "model": "media_types",
                                "label": "检测的媒体类型",
                                "multiple": True,
                                "chips": True,
                                "items": [
                                    {"title": "电视剧", "value": "电视剧"},
                                    {"title": "电影", "value": "电影"},
                                ],
                            }}),
                            col(6, {"component": "VTextField", "props": {
                                "model": "categories",
                                "label": "限定二级分类",
                                "placeholder": "多个用逗号分隔，留空表示不限，例如：日番,欧美剧",
                            }}),
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            col(12, {"component": "VAlert", "props": {
                                "type": "info",
                                "variant": "tonal",
                                "text": (
                                    "在整理入库前读取外挂字幕与内封文本字幕，确认含简体中文（含简繁双语）即放行，"
                                    "仅有繁体中文字幕判为生肉。没有中文字幕时检查画面内嵌字幕（硬字幕，不识别语言）："
                                    "检测到即放行，未检测到判为生肉。图形字幕、文本过少等无法确认的情况判为待复核；"
                                    "超时或检测出错只记录，不拦截。"
                                    "建议先用观察模式运行一段时间，确认记录无误后再切换到强制模式。"
                                ),
                            }}),
                            col(12, {"component": "VAlert", "props": {
                                "type": "warning",
                                "variant": "tonal",
                                "text": (
                                    "强制模式下被取消的文件会由 MoviePilot 记为整理失败。人工放行后，"
                                    "需要在整理历史中删除对应失败记录或重新整理，插件才会再次判断。"
                                    "本插件只读取文件，不会移动、删除或修改下载文件。"
                                ),
                            }}),
                        ],
                    },
                ],
            }
        ], dict(DEFAULT_CONFIG)

    def _api_path(self, name: str) -> str:
        """详情页按钮调用的插件接口路径（兼容插件分身的实例 ID）。"""
        return f"plugin/{self.__class__.__name__}/{name}"

    def get_page(self) -> list[dict]:
        """详情页：运行状态、最近检测记录与放行名单。"""
        records = self._store.records()
        allowlist = self._store.allowlist()
        allowed_paths = {entry.get("path") for entry in allowlist}
        counts = {key: 0 for key in VERDICT_LABELS}
        for record in records:
            counts[record.get("verdict")] = counts.get(record.get("verdict"), 0) + 1

        status = (
            f"当前：{'已启用' if self._enabled else '未启用'} · {MODE_LABELS.get(self._mode, self._mode)}"
            f" · 待复核时{'拦截' if self._review_action == 'block' else '放行'}。"
            f" 最近 {len(records)} 条记录：放行 {counts.get(PASS, 0)}、拦截 {counts.get(BLOCK, 0)}、"
            f"待复核 {counts.get(REVIEW, 0)}。"
        )
        page: list[dict] = [
            {"component": "VAlert", "props": {"type": "info", "variant": "tonal", "text": status, "class": "mb-3"}},
            {
                "component": "div",
                "props": {"class": "d-flex flex-wrap ga-2 mb-3"},
                "content": [
                    {
                        "component": "VBtn",
                        "props": {"color": "primary", "variant": "tonal", "size": "small"},
                        "text": f"清空检测缓存（{self._store.cache_size()} 条）",
                        "events": {"click": {"api": self._api_path("clear_cache"), "method": "get", "params": {}}},
                    },
                ],
            },
        ]

        if not records:
            page.append({"component": "div", "text": "暂无检测记录", "props": {"class": "text-center pa-4"}})
        else:
            rows = []
            for record in records[:200]:
                path = record.get("path") or ""
                allowed = path in allowed_paths
                verdict = record.get("verdict")
                # 已判放行且不在放行名单中的记录无需操作
                show_action = bool(path) and (allowed or verdict != PASS)
                action = {
                    "component": "VBtn",
                    "props": {"size": "small", "variant": "text",
                              "color": "warning" if allowed else "success"},
                    "text": "取消放行" if allowed else "放行",
                    "events": {"click": {
                        "api": self._api_path("disallow" if allowed else "allow"),
                        "method": "get",
                        "params": {"path": path},
                    }},
                }
                handled = "已拦截" if record.get("blocked") else ("仅记录" if record.get("would_block") else "-")
                if allowed:
                    handled = "已放行"
                rows.append({
                    "component": "tr",
                    "content": [
                        {"component": "td", "text": self._format_time(record.get("time"))},
                        {"component": "td", "text": record.get("title") or ""},
                        {"component": "td", "text": record.get("season_episode") or ""},
                        {"component": "td", "text": record.get("file") or ""},
                        {"component": "td", "text": VERDICT_LABELS.get(verdict, verdict or "")},
                        {"component": "td", "text": "；".join(record.get("reasons") or [])},
                        {"component": "td", "text": handled},
                        {"component": "td", "content": [action] if show_action else []},
                    ],
                })
            page.append(self._table(["时间", "媒体", "季集", "文件", "裁决", "原因", "处理", "操作"], rows))

        if allowlist:
            rows = []
            for entry in allowlist:
                rows.append({
                    "component": "tr",
                    "content": [
                        {"component": "td", "text": self._format_time(entry.get("time"))},
                        {"component": "td", "text": entry.get("path") or ""},
                        {"component": "td", "content": [{
                            "component": "VBtn",
                            "props": {"size": "small", "variant": "text", "color": "warning"},
                            "text": "取消放行",
                            "events": {"click": {"api": self._api_path("disallow"), "method": "get",
                                                 "params": {"path": entry.get("path") or ""}}},
                        }]},
                    ],
                })
            page.append({"component": "div", "props": {"class": "text-subtitle-1 mt-4 mb-2"}, "text": "放行名单"})
            page.append(self._table(["加入时间", "路径", "操作"], rows))
        return page

    @staticmethod
    def _table(headers: list[str], rows: list[dict]) -> dict:
        """生成 VTable 表格。"""
        return {
            "component": "VTable",
            "props": {"hover": True, "density": "compact"},
            "content": [
                {"component": "thead", "content": [{"component": "tr", "content": [
                    {"component": "th", "props": {"class": "text-start"}, "text": header} for header in headers
                ]}]},
                {"component": "tbody", "content": rows},
            ],
        }

    @staticmethod
    def _format_time(value: Any) -> str:
        """把时间戳格式化为本地时间文字。"""
        try:
            return datetime.fromtimestamp(float(value)).strftime("%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError, OSError):
            return ""

    # ------------------------------------------------------------------
    # 插件接口
    # ------------------------------------------------------------------

    def get_api(self) -> list[dict[str, Any]]:
        """注册放行、取消放行与清空缓存接口（需要登录令牌）。"""
        response_model = schemas.Response[dict[str, Any]]
        return [
            {"path": "/allow", "endpoint": self.api_allow, "methods": ["GET"], "auth": "bear",
             "summary": "放行文件", "response_model": response_model},
            {"path": "/disallow", "endpoint": self.api_disallow, "methods": ["GET"], "auth": "bear",
             "summary": "取消放行", "response_model": response_model},
            {"path": "/clear_cache", "endpoint": self.api_clear_cache, "methods": ["GET"], "auth": "bear",
             "summary": "清空检测缓存", "response_model": response_model},
        ]

    def api_allow(self, path: str = "") -> Any:
        """把文件加入放行名单；之后需要用户重新整理才会生效。"""
        path = (path or "").strip()
        if not path:
            return schemas.Response(success=False, message="缺少文件路径", data={})
        self._store.allow(path, file_fingerprint(Path(path)))
        logger.info(f"【{self.plugin_name}】已放行：{path}")
        return schemas.Response(success=True, message="已放行，请重新整理该文件", data={"path": path})

    def api_disallow(self, path: str = "") -> Any:
        """从放行名单移除文件。"""
        path = (path or "").strip()
        removed = bool(path) and self._store.disallow(path)
        if removed:
            logger.info(f"【{self.plugin_name}】已取消放行：{path}")
        return schemas.Response(success=removed, message="已取消放行" if removed else "放行名单中没有该文件",
                                data={"path": path})

    def api_clear_cache(self) -> Any:
        """清空检测缓存，之后的整理会重新检测。"""
        count = self._store.clear_cache()
        with self._lock:
            self._transient.clear()
        logger.info(f"【{self.plugin_name}】已清空检测缓存 {count} 条")
        return schemas.Response(success=True, message=f"已清空 {count} 条检测缓存", data={"count": count})

    # ------------------------------------------------------------------
    # 整理拦截事件
    # ------------------------------------------------------------------

    @eventmanager.register(ChainEventType.TransferIntercept, priority=EVENT_PRIORITY)
    def on_transfer_intercept(self, event: Event = None) -> None:
        """整理入库前的拦截事件；任何异常都放行，不影响宿主整理流程。"""
        try:
            self._handle_intercept(event)
        except Exception as err:  # noqa: BLE001 - 插件异常一律放行
            logger.error(f"【{self.plugin_name}】整理拦截处理异常，已放行：{err}\n{traceback.format_exc()}")

    def _scope_skip_reason(self, mediainfo: Any) -> str:
        """返回不在检测范围内的原因；在范围内时返回空字符串。"""
        mtype = getattr(mediainfo, "type", None)
        type_value = getattr(mtype, "value", mtype)
        if self._media_types and type_value not in self._media_types:
            return f"媒体类型 {type_value} 不在检测范围"
        if self._categories:
            category = getattr(mediainfo, "library_category", None) or getattr(mediainfo, "category", None)
            if category not in self._categories:
                return f"分类 {category} 不在检测范围"
        if self._exempt_chinese:
            original = str(getattr(mediainfo, "original_language", "") or "").strip().lower()
            if original in CHINESE_ORIGINAL_LANGUAGES:
                return f"原始语言为中文（{original}）"
        return ""

    def _handle_intercept(self, event: Any) -> None:
        """事件主流程：筛选范围、定位主视频、取得裁决并按运行模式决定是否取消整理。"""
        if not self.get_state() or event is None:
            return
        data = getattr(event, "event_data", None)
        if data is None or getattr(data, "cancel", False):
            return
        fileitem = getattr(data, "fileitem", None)
        if fileitem is None or getattr(fileitem, "type", None) == "dir":
            return
        raw_path = getattr(fileitem, "path", None)
        if not raw_path:
            return
        path = Path(raw_path)
        if not path.is_file():
            logger.debug(f"【{self.plugin_name}】非本地文件，跳过：{raw_path}")
            return
        mediainfo = getattr(data, "mediainfo", None)
        skip_reason = self._scope_skip_reason(mediainfo)
        if skip_reason:
            logger.debug(f"【{self.plugin_name}】{skip_reason}，跳过：{path.name}")
            return

        attachment = not is_video(path)
        video = find_main_video(path, VIDEO_EXTS) if attachment else path
        if video is None:
            return
        meta = getattr(data, "meta", None)
        outcome = self._evaluate(video, meta, mediainfo, attachment=attachment)
        if outcome is None:
            return
        verdict, allowed = outcome
        if allowed or not self._should_block(verdict) or self._mode != MODE_ENFORCE:
            return

        reason = verdict.reason_text or verdict.label
        if attachment:
            reason = f"随主视频 {video.name} 拦截（{reason}）"
        data.cancel = True
        data.source = self.plugin_name
        data.reason = _sanitize_reason(f"{self.plugin_name}：{reason}")
        logger.info(f"【{self.plugin_name}】已拦截整理：{path.name}，{data.reason}")

    def _should_block(self, verdict: Verdict) -> bool:
        """裁决是否需要拦截（待复核按设置处理）。

        超时、工具缺失、读取失败等临时原因导致的待复核一律放行，只做记录：
        宿主会冻结拦截裁决，误拦后需用户手动重新生成计划，代价高于漏检。
        """
        if verdict.verdict == BLOCK:
            return True
        return verdict.verdict == REVIEW and not verdict.transient and self._review_action == "block"

    def _video_lock(self, key: str) -> threading.Lock:
        """同一视频的检测串行执行，使视频与附件事件共用一次检测结果。"""
        with self._lock:
            if len(self._video_locks) > 512:
                self._video_locks = {k: v for k, v in self._video_locks.items() if v.locked()}
            return self._video_locks.setdefault(key, threading.Lock())

    def _evaluate(self, video: Path, meta: Any, mediainfo: Any, *, attachment: bool) -> tuple[Verdict, bool] | None:
        """返回 (裁决, 是否在放行名单)；视频无法读取时返回 None。"""
        fp = file_fingerprint(video)
        if fp is None:
            return None
        if self._store.is_allowed(str(video), fp):
            logger.info(f"【{self.plugin_name}】放行名单命中，直接放行：{video.name}")
            return Verdict(PASS, ["放行名单"]), True

        with self._video_lock(fp):
            hardsub = self._hardsub  # 固定本次检测使用的开关，避免检测期间配置变化导致缓存标记不符
            verdict = self._cached_verdict(fp, hardsub)
            fresh = verdict is None
            if verdict is None:
                verdict = detect(video, timeout=self._timeout, hardsub=hardsub)
                self._cache_verdict(fp, verdict, hardsub)
                logger.info(f"【{self.plugin_name}】{video.name}：{verdict.label}（{verdict.reason_text}），"
                            f"耗时 {verdict.duration:.1f} 秒")
                for line in _evidence_summary(verdict, limit=20):
                    logger.debug(f"【{self.plugin_name}】  {line}")
            if fresh or not attachment:
                self._record(video, fp, verdict, meta, mediainfo)
        return verdict, False

    def _cached_verdict(self, fp: str, hardsub: bool) -> Verdict | None:
        """先查内存中的临时裁决，再查持久化缓存。

        检测时的 hardsub 开关与当前配置不一致时视为未命中，切换开关后重新检测。
        """
        now = time.monotonic()
        with self._lock:
            self._transient = {k: v for k, v in self._transient.items() if v[0] > now}
            entry = self._transient.get(fp)
        if entry is not None and entry[1] == hardsub:
            return entry[2]
        cached = self._store.get_cached(fp)
        if (cached is None or cached.get("detector") != DETECTOR_VERSION
                or cached.get("hardsub") != hardsub):
            return None
        return Verdict.from_dict(cached)

    def _cache_verdict(self, fp: str, verdict: Verdict, hardsub: bool) -> None:
        """稳定裁决写入持久化缓存；临时裁决只在内存保留一段时间。"""
        if verdict.transient:
            with self._lock:
                self._transient[fp] = (time.monotonic() + TRANSIENT_TTL_SECONDS, hardsub, verdict)
            return
        self._store.put_cached(fp, {"detector": DETECTOR_VERSION, "hardsub": hardsub,
                                    "verdict": verdict.verdict,
                                    "reasons": verdict.reasons,
                                    "evidence": _evidence_summary(verdict), "duration": verdict.duration})

    def _record(self, video: Path, fp: str, verdict: Verdict, meta: Any, mediainfo: Any) -> None:
        """写入检测记录并加入通知汇总。"""
        would_block = self._should_block(verdict)
        blocked = would_block and self._mode == MODE_ENFORCE
        season, season_episode = _season_episode(meta, mediainfo)
        title = getattr(mediainfo, "title", None) or getattr(meta, "name", None) or video.stem
        year = getattr(mediainfo, "year", None)
        record = {
            "time": time.time(),
            "title": f"{title} ({year})" if year else str(title),
            "season_episode": season_episode,
            "file": video.name,
            "path": str(video),
            "fingerprint": fp,
            "verdict": verdict.verdict,
            "reasons": list(verdict.reasons),
            "evidence": _evidence_summary(verdict),
            "mode": self._mode,
            "blocked": blocked,
            "would_block": would_block,
        }
        self._store.add_record(record)
        if self._notify:
            self._queue_notification(str(title), season, fp, record)

    # ------------------------------------------------------------------
    # 通知汇总
    # ------------------------------------------------------------------

    def _queue_notification(self, title: str, season: int | None, fp: str, record: dict[str, Any]) -> None:
        """按（标题, 季）聚合检测结果，静默窗口结束后统一发送。"""
        with self._lock:
            self._pending.setdefault((title, season), {})[fp] = record
        self._schedule_flush()

    @staticmethod
    def _scheduler_sdk() -> Any:
        """宿主提供一次性任务接口时返回调度 SDK，否则返回 None。"""
        try:
            from app.sdk import scheduler as scheduler_sdk
        except ImportError:
            return None
        return scheduler_sdk if hasattr(scheduler_sdk, "add_plugin_once_job") else None

    def _schedule_flush(self) -> None:
        """重新开始静默计时：优先交给宿主调度器（同 ID 任务会被替换），否则使用 threading.Timer。"""
        scheduler_sdk = self._scheduler_sdk()
        if scheduler_sdk is not None:
            try:
                if scheduler_sdk.add_plugin_once_job(
                    self.__class__.__name__, NOTIFY_JOB_ID, self._flush_notifications,
                    f"{self.plugin_name}检测汇总通知", delay_seconds=NOTIFY_QUIET_SECONDS,
                ):
                    return
            except Exception as err:  # noqa: BLE001 - 调度失败时退回本地定时器
                logger.debug(f"【{self.plugin_name}】宿主调度器不可用，改用本地定时器：{err}")
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(NOTIFY_QUIET_SECONDS, self._flush_notifications)
            self._timer.daemon = True
            self._timer.start()

    def _cancel_flush(self) -> None:
        """取消待发送的汇总任务。"""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
        scheduler_sdk = self._scheduler_sdk()
        if scheduler_sdk is not None and hasattr(scheduler_sdk, "remove_plugin_once_job"):
            try:
                scheduler_sdk.remove_plugin_once_job(self.__class__.__name__, NOTIFY_JOB_ID)
            except Exception as err:  # noqa: BLE001
                logger.debug(f"【{self.plugin_name}】取消汇总任务失败：{err}")

    def build_report(self, title: str, season: int | None, records: list[dict[str, Any]]) -> str:
        """生成一组（标题, 季）的汇总文字。"""
        total = len(records)
        passed = sum(1 for r in records if r.get("verdict") == PASS)
        blocked = sum(1 for r in records if r.get("verdict") == BLOCK)
        review = sum(1 for r in records if r.get("verdict") == REVIEW)
        skipped = sum(1 for r in records if r.get("verdict") == SKIP)
        header = f"《{title}》" + (f" 第 {season} 季" if season is not None else "")
        counts = f"检测 {total} 个：放行 {passed} · 拦截 {blocked} · 待复核 {review}"
        if skipped:
            counts += f" · 跳过 {skipped}"
        lines = [header, counts]
        abnormal = sorted((r for r in records if r.get("verdict") in (BLOCK, REVIEW)),
                          key=lambda r: (r.get("season_episode") or "", r.get("file") or ""))
        if abnormal:
            lines.append("异常：")
            for r in abnormal[:20]:
                name = r.get("season_episode") or r.get("file") or ""
                label = VERDICT_LABELS.get(r.get("verdict"), r.get("verdict"))
                lines.append(f"· {name} {label}：{'；'.join(r.get('reasons') or [])}")
            if len(abnormal) > 20:
                lines.append(f"· 等共 {len(abnormal)} 个")
        if any(r.get("mode") == MODE_OBSERVE for r in records):
            lines.append("当前为观察模式，仅记录未拦截。")
        return "\n".join(lines)

    def _flush_notifications(self) -> None:
        """发送所有待汇总的检测报告。"""
        with self._lock:
            pending = self._pending
            self._pending = {}
            self._timer = None
        if not self._notify:
            return
        for (title, season), entries in pending.items():
            try:
                self.post_message(mtype=MessageType.Plugin, title=NOTIFY_TITLE,
                                  text=self.build_report(title, season, list(entries.values())))
            except Exception as err:  # noqa: BLE001
                logger.error(f"【{self.plugin_name}】发送检测汇总失败：{err}")
