"""整理拦截事件处理（假宿主，替换检测函数）。"""

from types import SimpleNamespace

import app.plugins.rawbegone as plugin_module
import pytest
from app.plugins.rawbegone import RawBeGone
from app.plugins.rawbegone.detector import BLOCK, PASS, REVIEW, Verdict
from app.schemas.types import ChainEventType, MediaType
from app.sdk.events import eventmanager


@pytest.fixture
def calls(monkeypatch):
    """替换检测函数：按文件名决定裁决，并记录调用次数。"""
    seen = []
    verdicts = {}

    def fake_detect(path, timeout=60, **kwargs):
        seen.append(path.name)
        result = verdicts.get(path.name, Verdict(PASS, ["内封字幕轨 #2 为简体中文"]))
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(plugin_module, "detect", fake_detect)
    return SimpleNamespace(seen=seen, verdicts=verdicts)


def make_plugin(**config):
    plugin = RawBeGone()
    plugin.init_plugin({"enabled": True, **config})
    return plugin


def make_event(path, *, mtype=MediaType.TV, file_type="file", meta=True, cancel=False, original_language="ja",
               category="日番"):
    fileitem = SimpleNamespace(storage="local", path=str(path), name=path.name, type=file_type,
                               extension=path.suffix.lstrip("."))
    mediainfo = SimpleNamespace(type=mtype, title="测试番剧", year="2024", category=category,
                                library_category=category, original_language=original_language, season=1)
    data = SimpleNamespace(
        fileitem=fileitem,
        meta=SimpleNamespace(begin_season=1, begin_episode=3, end_episode=None) if meta else None,
        mediainfo=mediainfo,
        target_storage="local",
        target_path=path,
        transfer_type="link",
        options=None,
        cancel=cancel,
        source="未知拦截源",
        reason="",
    )
    return SimpleNamespace(event_type=ChainEventType.TransferIntercept, event_data=data)


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "EP03.mkv"
    path.write_bytes(b"video")
    return path


def test_registered_with_priority():
    assert (ChainEventType.TransferIntercept, 90) in eventmanager.registered


def test_plugin_metadata():
    assert RawBeGone.plugin_name == "生肉退散"
    assert RawBeGone.plugin_version == "0.2.0"
    assert RawBeGone.plugin_config_prefix == "rawbegone_"
    assert RawBeGone.plugin_author == "iWilliamColl"


def test_state_and_defaults():
    plugin = RawBeGone()
    plugin.init_plugin({})
    assert not plugin.get_state()
    plugin.init_plugin({"enabled": True, "mode": "off"})
    assert not plugin.get_state()
    plugin.init_plugin({"enabled": True})
    assert plugin.get_state() and plugin._mode == "observe"
    form, defaults = plugin.get_form()
    assert defaults == {
        "enabled": False, "mode": "observe", "media_types": ["电视剧"], "categories": "",
        "exempt_chinese_original": True, "review_action": "block", "timeout": 60, "hardsub": True,
        "notify": False,
    }
    models = set()

    def walk(node):
        if isinstance(node, dict):
            model = (node.get("props") or {}).get("model")
            if model:
                models.add(model)
            for child in node.get("content") or []:
                walk(child)

    for node in form:
        walk(node)
    assert models == set(defaults)


def test_observe_does_not_cancel(calls, video):
    calls.verdicts["EP03.mkv"] = Verdict(BLOCK, ["仅检测到繁体中文字幕"])
    plugin = make_plugin(mode="observe")
    event = make_event(video)
    plugin.on_transfer_intercept(event)
    assert event.event_data.cancel is False
    record = plugin._store.records()[0]
    assert record["verdict"] == BLOCK and record["would_block"] and not record["blocked"]
    assert record["season_episode"] == "S01E03"


def test_enforce_blocks_with_reason(calls, video):
    calls.verdicts["EP03.mkv"] = Verdict(BLOCK, ["仅检测到繁体中文字幕"])
    plugin = make_plugin(mode="enforce")
    event = make_event(video)
    plugin.on_transfer_intercept(event)
    data = event.event_data
    assert data.cancel is True
    assert data.source == "生肉退散"
    assert data.reason == "生肉退散：仅检测到繁体中文字幕"
    assert plugin._store.records()[0]["blocked"] is True


def test_enforce_pass_does_not_cancel(calls, video):
    plugin = make_plugin(mode="enforce")
    event = make_event(video)
    plugin.on_transfer_intercept(event)
    assert event.event_data.cancel is False


def test_review_action(calls, video):
    calls.verdicts["EP03.mkv"] = Verdict(REVIEW, ["存在 1 条图形字幕轨"])
    plugin = make_plugin(mode="enforce", review_action="pass")
    event = make_event(video)
    plugin.on_transfer_intercept(event)
    assert event.event_data.cancel is False

    plugin = make_plugin(mode="enforce", review_action="block")
    event = make_event(video)
    plugin.on_transfer_intercept(event)
    assert event.event_data.cancel is True
    assert "图形字幕" in event.event_data.reason


def test_exception_lets_file_through(calls, video):
    calls.verdicts["EP03.mkv"] = RuntimeError("boom")
    plugin = make_plugin(mode="enforce")
    event = make_event(video)
    plugin.on_transfer_intercept(event)
    assert event.event_data.cancel is False


def test_already_cancelled_is_untouched(calls, video):
    plugin = make_plugin(mode="enforce")
    event = make_event(video, cancel=True)
    event.event_data.source = "其他插件"
    event.event_data.reason = "其他原因"
    plugin.on_transfer_intercept(event)
    assert calls.seen == []
    assert event.event_data.source == "其他插件" and event.event_data.reason == "其他原因"


def test_directory_event_skipped(calls, tmp_path):
    plugin = make_plugin(mode="enforce")
    event = make_event(tmp_path, file_type="dir", meta=False)
    plugin.on_transfer_intercept(event)
    assert calls.seen == [] and event.event_data.cancel is False


def test_missing_local_file_skipped(calls, tmp_path):
    plugin = make_plugin(mode="enforce")
    event = make_event(tmp_path / "remote.mkv")
    plugin.on_transfer_intercept(event)
    assert calls.seen == []


def test_out_of_scope_skipped(calls, video):
    plugin = make_plugin(mode="enforce")
    plugin.on_transfer_intercept(make_event(video, mtype=MediaType.MOVIE))
    plugin.on_transfer_intercept(make_event(video, original_language="zh"))
    assert calls.seen == []

    plugin = make_plugin(mode="enforce", categories="欧美剧，国漫")
    plugin.on_transfer_intercept(make_event(video, category="日番"))
    assert calls.seen == []
    plugin.on_transfer_intercept(make_event(video, category="欧美剧"))
    assert calls.seen == ["EP03.mkv"]


def test_chinese_original_checked_when_exemption_disabled(calls, video):
    plugin = make_plugin(mode="enforce", exempt_chinese_original=False)
    plugin.on_transfer_intercept(make_event(video, original_language="zh"))
    assert calls.seen == ["EP03.mkv"]


def test_attachment_follows_video(calls, video):
    subtitle = video.with_name("EP03.cht.ass")
    subtitle.write_text("x", encoding="utf-8")
    audio = video.with_name("EP03.mka")
    audio.write_bytes(b"a")
    orphan = video.with_name("Extra.ass")
    orphan.write_text("x", encoding="utf-8")
    calls.verdicts["EP03.mkv"] = Verdict(BLOCK, ["仅检测到繁体中文字幕"])
    plugin = make_plugin(mode="enforce")

    first = make_event(subtitle)  # 附件先于视频到达
    plugin.on_transfer_intercept(first)
    assert first.event_data.cancel is True
    assert "随主视频 EP03.mkv 拦截" in first.event_data.reason

    main = make_event(video)
    plugin.on_transfer_intercept(main)
    assert main.event_data.cancel is True

    second = make_event(audio)
    plugin.on_transfer_intercept(second)
    assert second.event_data.cancel is True

    lone = make_event(orphan)
    plugin.on_transfer_intercept(lone)
    assert lone.event_data.cancel is False

    assert calls.seen == ["EP03.mkv"]  # 只检测一次，其余使用缓存
    assert len(plugin._store.records()) == 1


def test_allowlist_overrides_block(calls, video):
    calls.verdicts["EP03.mkv"] = Verdict(BLOCK, ["仅检测到英文字幕"])
    plugin = make_plugin(mode="enforce")
    response = plugin.api_allow(str(video))
    assert response.success
    event = make_event(video)
    plugin.on_transfer_intercept(event)
    assert event.event_data.cancel is False
    assert calls.seen == []

    assert plugin.api_disallow(str(video)).success
    plugin.on_transfer_intercept(event)
    assert event.event_data.cancel is True


def test_clear_cache_api(calls, video):
    plugin = make_plugin(mode="observe")
    plugin.on_transfer_intercept(make_event(video))
    assert plugin.api_clear_cache().data == {"count": 1}
    plugin.on_transfer_intercept(make_event(video))
    assert calls.seen == ["EP03.mkv", "EP03.mkv"]


def test_api_declaration():
    plugin = make_plugin()
    routes = {route["path"]: route for route in plugin.get_api()}
    assert set(routes) == {"/allow", "/disallow", "/clear_cache"}
    assert all(route["auth"] == "bear" for route in routes.values())


def test_page_renders_records(calls, video):
    calls.verdicts["EP03.mkv"] = Verdict(BLOCK, ["仅检测到繁体中文字幕"])
    plugin = make_plugin(mode="enforce")
    assert plugin.get_page()  # 无记录时也能渲染
    plugin.on_transfer_intercept(make_event(video))
    plugin.api_allow(str(video))
    page = plugin.get_page()
    text = repr(page)
    assert "EP03.mkv" in text and "生肉拦截" in text and "取消放行" in text
    assert "plugin/RawBeGone/disallow" in text


def _action_cells(page):
    """返回检测记录表中每行「操作」列的内容。"""
    table = next(item for item in page if item.get("component") == "VTable")
    body = next(part for part in table["content"] if part.get("component") == "tbody")
    return [row["content"][-1].get("content") for row in body["content"]]


def test_page_hides_allow_button_for_passed_records(calls, video):
    calls.verdicts["EP03.mkv"] = Verdict(PASS, ["内封字幕轨 #2 为简体中文"])
    plugin = make_plugin()
    plugin.on_transfer_intercept(make_event(video))
    assert _action_cells(plugin.get_page()) == [[]]


def test_page_shows_allow_button_for_blocked_records(calls, video):
    calls.verdicts["EP03.mkv"] = Verdict(BLOCK, ["没有任何字幕，画面也未检测到硬字幕"])
    plugin = make_plugin()
    plugin.on_transfer_intercept(make_event(video))
    cells = _action_cells(plugin.get_page())
    assert len(cells) == 1 and cells[0][0]["text"] == "放行"


def test_notification_aggregated_without_sending(calls, tmp_path, monkeypatch):
    scheduled = []
    monkeypatch.setattr(RawBeGone, "_schedule_flush", lambda self: scheduled.append(1))
    plugin = make_plugin(mode="observe", notify=True)
    for ep, verdict in ((1, Verdict(PASS, ["ok"])), (2, Verdict(BLOCK, ["仅检测到繁体中文字幕"])),
                        (3, Verdict(REVIEW, ["存在 1 条图形字幕轨"]))):
        path = tmp_path / f"EP0{ep}.mkv"
        path.write_bytes(b"v")
        calls.verdicts[path.name] = verdict
        event = make_event(path)
        event.event_data.meta.begin_episode = ep
        plugin.on_transfer_intercept(event)
    assert len(scheduled) == 3 and plugin.sent == []
    plugin._flush_notifications()
    assert len(plugin.sent) == 1
    message = plugin.sent[0]
    assert message["title"] == "🍖 生肉退散 · 字幕检测报告"
    assert "检测 3 个：放行 1 · 拦截 1 · 待复核 1" in message["text"]
    assert "S01E02 生肉拦截：仅检测到繁体中文字幕" in message["text"]
    assert "观察模式" in message["text"]


def test_timer_fallback_is_cancelled_on_stop(calls, video):
    plugin = make_plugin(mode="observe", notify=True)
    plugin.on_transfer_intercept(make_event(video))
    assert plugin._timer is not None and plugin._timer.daemon
    plugin.stop_service()
    assert plugin._timer is None and plugin._pending == {}
    assert plugin.sent == []


def test_transient_review_is_not_persisted(calls, video):
    calls.verdicts["EP03.mkv"] = Verdict(REVIEW, ["检测超时，未能读取内封字幕"], transient=True)
    subtitle = video.with_name("EP03.ass")
    subtitle.write_text("x", encoding="utf-8")
    plugin = make_plugin(mode="enforce")
    plugin.on_transfer_intercept(make_event(video))
    plugin.on_transfer_intercept(make_event(subtitle))
    assert calls.seen == ["EP03.mkv"]  # 同一批附件复用内存中的临时裁决
    assert plugin._store.cache_size() == 0
    plugin._transient.clear()  # 模拟过期
    plugin.on_transfer_intercept(make_event(video))
    assert calls.seen == ["EP03.mkv", "EP03.mkv"]


def test_transient_review_never_blocks(calls, video):
    """超时、工具缺失等临时原因导致的待复核，即使 review_action=block 也只记录不拦截。"""
    calls.verdicts["EP03.mkv"] = Verdict(REVIEW, ["检测超时，未能读取内封字幕"], transient=True)
    subtitle = video.with_name("EP03.ass")
    subtitle.write_text("x", encoding="utf-8")
    plugin = make_plugin(mode="enforce", review_action="block")
    event = make_event(video)
    plugin.on_transfer_intercept(event)
    assert event.event_data.cancel is False
    attachment_event = make_event(subtitle)
    plugin.on_transfer_intercept(attachment_event)
    assert attachment_event.event_data.cancel is False
    record = plugin._store.records()[0]
    assert record["verdict"] == REVIEW and not record["would_block"] and not record["blocked"]


def test_hardsub_option_passed_to_detector(monkeypatch, video):
    seen = []

    def fake_detect(path, timeout=60, **kwargs):
        seen.append(kwargs.get("hardsub"))
        return Verdict(PASS, ["测试"])

    monkeypatch.setattr(plugin_module, "detect", fake_detect)
    make_plugin().on_transfer_intercept(make_event(video))
    other = video.with_name("EP04.mkv")
    other.write_bytes(b"video")
    make_plugin(hardsub=False).on_transfer_intercept(make_event(other))
    assert seen == [True, False]


def test_cache_from_old_detector_is_ignored(calls, video):
    plugin = make_plugin()
    plugin.on_transfer_intercept(make_event(video))
    assert calls.seen == ["EP03.mkv"]
    fp = next(iter(plugin._store._load_dict("cache")))
    entry = plugin._store.get_cached(fp)
    assert entry["detector"] == plugin_module.DETECTOR_VERSION
    plugin.on_transfer_intercept(make_event(video))
    assert calls.seen == ["EP03.mkv"]  # 同版本缓存命中
    entry.pop("detector")
    plugin._store.put_cached(fp, entry)  # 模拟 0.1.0 写入的缓存
    plugin.on_transfer_intercept(make_event(video))
    assert calls.seen == ["EP03.mkv", "EP03.mkv"]


def test_hardsub_evidence_summary():
    verdict = Verdict(PASS, ["x"], evidence=[{"source": "hardsub", "result": "found", "valid": 9, "hits": 6,
                                               "method": "seek"}])
    assert plugin_module._evidence_summary(verdict) == ["硬字幕：检测到（同位置 6/9 帧）"]


def test_cache_is_invalidated_when_hardsub_toggled(calls, video):
    """切换 hardsub 开关后，持久缓存不再命中，重新检测。"""
    plugin = make_plugin()
    plugin.on_transfer_intercept(make_event(video))
    plugin.on_transfer_intercept(make_event(video))
    assert calls.seen == ["EP03.mkv"]
    plugin.init_plugin({"enabled": True, "hardsub": False})
    plugin.on_transfer_intercept(make_event(video))
    assert calls.seen == ["EP03.mkv", "EP03.mkv"]
    plugin.init_plugin({"enabled": True, "hardsub": True})
    plugin.on_transfer_intercept(make_event(video))
    assert len(calls.seen) == 3


def test_transient_cache_is_invalidated_when_hardsub_toggled(calls, video):
    calls.verdicts["EP03.mkv"] = Verdict(REVIEW, ["硬字幕检测未完成"], transient=True)
    plugin = make_plugin()
    plugin.on_transfer_intercept(make_event(video))
    plugin.on_transfer_intercept(make_event(video))
    assert calls.seen == ["EP03.mkv"]
    plugin.init_plugin({"enabled": True, "hardsub": False})
    plugin.on_transfer_intercept(make_event(video))
    assert calls.seen == ["EP03.mkv", "EP03.mkv"]
