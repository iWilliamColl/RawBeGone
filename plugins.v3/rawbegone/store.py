"""检测缓存、检测记录与放行名单的持久化。

本模块不依赖 MoviePilot 宿主：构造时注入读写函数（插件中为 get_data/save_data），
便于离线测试。所有公开方法线程安全。
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

KEY_CACHE = "cache"
KEY_RECORDS = "records"
KEY_ALLOWLIST = "allowlist"

DEFAULT_MAX_RECORDS = 500
DEFAULT_MAX_CACHE = 3000


def fingerprint(path: str | Path, size: int | None, mtime: float | None) -> str:
    """由路径、大小与修改时间（取整秒）组成文件指纹。"""
    return f"{path}|{int(size or 0)}|{int(mtime or 0)}"


def file_fingerprint(path: Path) -> str | None:
    """读取本地文件状态生成指纹；文件不存在时返回 None。"""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return fingerprint(path, stat.st_size, stat.st_mtime)


class Store:
    """插件数据存取：检测缓存（按指纹）、最近检测记录、放行名单（按指纹与路径）。"""

    def __init__(
        self,
        getter: Callable[[str], Any],
        setter: Callable[[str, Any], None],
        *,
        max_records: int = DEFAULT_MAX_RECORDS,
        max_cache: int = DEFAULT_MAX_CACHE,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._get = getter
        self._set = setter
        self._max_records = max_records
        self._max_cache = max_cache
        self._clock = clock
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # 内部读写
    # ------------------------------------------------------------------

    def _load_dict(self, key: str) -> dict[str, Any]:
        """读取字典型数据，格式异常时返回空字典。"""
        data = self._get(key)
        return dict(data) if isinstance(data, dict) else {}

    def _load_list(self, key: str) -> list[dict[str, Any]]:
        """读取列表型数据，过滤非字典项。"""
        data = self._get(key)
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    # ------------------------------------------------------------------
    # 检测缓存
    # ------------------------------------------------------------------

    def get_cached(self, fp: str) -> dict[str, Any] | None:
        """按指纹读取缓存的检测结果。"""
        with self._lock:
            entry = self._load_dict(KEY_CACHE).get(fp)
            return dict(entry["result"]) if isinstance(entry, dict) and isinstance(entry.get("result"), dict) else None

    def put_cached(self, fp: str, result: dict[str, Any]) -> None:
        """写入检测结果，超过上限时淘汰最早的条目。"""
        with self._lock:
            cache = self._load_dict(KEY_CACHE)
            cache[fp] = {"time": self._clock(), "result": result}
            if len(cache) > self._max_cache:
                ordered = sorted(cache.items(), key=lambda kv: float((kv[1] or {}).get("time") or 0))
                cache = dict(ordered[len(cache) - self._max_cache:])
            self._set(KEY_CACHE, cache)

    def clear_cache(self) -> int:
        """清空检测缓存，返回清除的条目数。"""
        with self._lock:
            count = len(self._load_dict(KEY_CACHE))
            self._set(KEY_CACHE, {})
            return count

    def cache_size(self) -> int:
        """缓存条目数。"""
        with self._lock:
            return len(self._load_dict(KEY_CACHE))

    # ------------------------------------------------------------------
    # 检测记录
    # ------------------------------------------------------------------

    def add_record(self, record: dict[str, Any]) -> None:
        """新增检测记录；同一指纹的旧记录被替换，最新记录排在最前。"""
        with self._lock:
            record = dict(record)
            record.setdefault("time", self._clock())
            fp = record.get("fingerprint")
            records = [r for r in self._load_list(KEY_RECORDS) if not fp or r.get("fingerprint") != fp]
            records.insert(0, record)
            self._set(KEY_RECORDS, records[: self._max_records])

    def records(self) -> list[dict[str, Any]]:
        """返回检测记录（最新在前）。"""
        with self._lock:
            return self._load_list(KEY_RECORDS)

    def clear_records(self) -> None:
        """清空检测记录。"""
        with self._lock:
            self._set(KEY_RECORDS, [])

    # ------------------------------------------------------------------
    # 放行名单
    # ------------------------------------------------------------------

    def allow(self, path: str, fp: str | None = None, note: str = "") -> None:
        """把文件加入放行名单（同一路径只保留一条）。"""
        with self._lock:
            entries = [e for e in self._load_list(KEY_ALLOWLIST) if e.get("path") != path]
            entries.insert(0, {"path": path, "fingerprint": fp or "", "time": self._clock(), "note": note})
            self._set(KEY_ALLOWLIST, entries)

    def disallow(self, path: str) -> bool:
        """从放行名单移除文件，返回是否确有移除。"""
        with self._lock:
            entries = self._load_list(KEY_ALLOWLIST)
            kept = [e for e in entries if e.get("path") != path]
            if len(kept) == len(entries):
                return False
            self._set(KEY_ALLOWLIST, kept)
            return True

    def is_allowed(self, path: str, fp: str | None = None) -> bool:
        """路径或指纹命中放行名单即视为放行。"""
        with self._lock:
            for entry in self._load_list(KEY_ALLOWLIST):
                if entry.get("path") == path:
                    return True
                if fp and entry.get("fingerprint") == fp:
                    return True
            return False

    def allowlist(self) -> list[dict[str, Any]]:
        """返回放行名单（最新在前）。"""
        with self._lock:
            return self._load_list(KEY_ALLOWLIST)
