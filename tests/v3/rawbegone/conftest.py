"""生肉退散测试引导：注入最小的假宿主模块，按生产路径 ``app.plugins.rawbegone`` 导入插件。

本仓库独立于 MoviePilot 宿主，测试完全离线运行。这里只模拟 ``__init__.py`` 实际导入的宿主符号：
``app.schemas.Response``、``app.schemas.types``、``app.sdk.events``、``app.sdk.logging``、
``app.sdk.plugin._PluginBase``。其余模块（probe / subtitles / lang / detector / store）本身不导入宿主。
"""

from __future__ import annotations

import logging
import sys
import types
from enum import Enum
from pathlib import Path
from typing import Any, Generic, TypeVar

import pytest

ROOT = Path(__file__).resolve().parents[3]
PLUGINS_DIR = ROOT / "plugins.v3"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _module(name: str, package: bool = False) -> types.ModuleType:
    """创建并登记假模块。"""
    module = types.ModuleType(name)
    if package:
        module.__path__ = []  # type: ignore[attr-defined]
    sys.modules[name] = module
    return module


class ChainEventType(Enum):
    """宿主链式事件类型（仅保留用到的成员）。"""

    TransferIntercept = "transfer.intercept"


class MessageType(Enum):
    """宿主通知消息类型（仅保留用到的成员）。"""

    Plugin = "插件"


class MediaType(Enum):
    """宿主媒体类型。"""

    MOVIE = "电影"
    TV = "电视剧"
    MUSIC = "音乐"


DataT = TypeVar("DataT")


class Response(Generic[DataT]):
    """宿主 schemas.Response 的最小替身，支持 Response[T] 写法。"""

    def __init__(self, success: bool, message: str = "", data: Any = None) -> None:
        self.success = success
        self.message = message
        self.data = data


class FakeEventManager:
    """eventmanager.register 返回原函数，不做真实注册。"""

    def __init__(self) -> None:
        self.registered: list[tuple[Any, int | None]] = []

    def register(self, etype: Any, priority: int | None = None):
        def decorator(func):
            self.registered.append((etype, priority))
            return func
        return decorator


class Event:
    """宿主 Event 的最小替身。"""

    def __init__(self, event_type: Any = None, event_data: Any = None) -> None:
        self.event_type = event_type
        self.event_data = event_data


class FakePluginBase:
    """_PluginBase 的最小替身：插件数据保存在内存，消息记录在 sent 列表中，绝不真正发送。"""

    plugin_name = ""

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self.sent: list[dict[str, Any]] = []

    def get_data(self, key: str | None = None, plugin_id: str | None = None) -> Any:
        return self._data.get(key) if key else dict(self._data)

    def save_data(self, key: str, value: Any, plugin_id: str | None = None) -> None:
        self._data[key] = value

    def del_data(self, key: str, plugin_id: str | None = None) -> Any:
        return self._data.pop(key, None)

    def post_message(self, channel: Any = None, mtype: Any = None, title: str | None = None,
                     text: str | None = None, **kwargs: Any) -> None:
        self.sent.append({"mtype": mtype, "title": title, "text": text})

    def update_config(self, config: dict, plugin_id: str | None = None) -> bool:
        self._config = config
        return True


def _install_fake_host() -> FakeEventManager:
    """登记假宿主模块，并让 app.plugins 指向本仓库的 plugins.v3 目录。"""
    app = _module("app", package=True)
    plugins = _module("app.plugins", package=True)
    plugins.__path__ = [str(PLUGINS_DIR)]  # type: ignore[attr-defined]
    app.plugins = plugins  # type: ignore[attr-defined]

    schemas = _module("app.schemas", package=True)
    schemas.Response = Response  # type: ignore[attr-defined]
    schema_types = _module("app.schemas.types")
    schema_types.ChainEventType = ChainEventType  # type: ignore[attr-defined]
    schema_types.MessageType = MessageType  # type: ignore[attr-defined]
    schema_types.MediaType = MediaType  # type: ignore[attr-defined]
    schemas.types = schema_types  # type: ignore[attr-defined]
    app.schemas = schemas  # type: ignore[attr-defined]

    sdk = _module("app.sdk", package=True)
    app.sdk = sdk  # type: ignore[attr-defined]
    events = _module("app.sdk.events")
    manager = FakeEventManager()
    events.eventmanager = manager  # type: ignore[attr-defined]
    events.Event = Event  # type: ignore[attr-defined]
    sdk.events = events  # type: ignore[attr-defined]
    log = _module("app.sdk.logging")
    log.logger = logging.getLogger("rawbegone-test")  # type: ignore[attr-defined]
    sdk.logging = log  # type: ignore[attr-defined]
    plugin = _module("app.sdk.plugin")
    plugin._PluginBase = FakePluginBase  # type: ignore[attr-defined]
    sdk.plugin = plugin  # type: ignore[attr-defined]
    return manager


EVENT_MANAGER = _install_fake_host()


@pytest.fixture
def fixtures_dir() -> Path:
    """测试样例目录。"""
    return FIXTURES
