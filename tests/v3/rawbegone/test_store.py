"""缓存、检测记录与放行名单。"""

from app.plugins.rawbegone import store as store_module
from app.plugins.rawbegone.store import Store, fingerprint


def _store(**kwargs):
    data = {}
    clock = iter(range(1, 100000))
    return Store(data.get, data.__setitem__, clock=lambda: next(clock), **kwargs), data


def test_fingerprint():
    assert fingerprint("/a.mkv", 10, 1.9) == "/a.mkv|10|1"


def test_file_fingerprint(tmp_path):
    path = tmp_path / "a.mkv"
    assert store_module.file_fingerprint(path) is None
    path.write_bytes(b"1234")
    assert store_module.file_fingerprint(path).startswith(f"{path}|4|")


def test_cache_roundtrip_and_prune():
    store, _ = _store(max_cache=2)
    store.put_cached("a", {"verdict": "pass"})
    store.put_cached("b", {"verdict": "block"})
    store.put_cached("c", {"verdict": "review"})
    assert store.get_cached("a") is None
    assert store.get_cached("c") == {"verdict": "review"}
    assert store.cache_size() == 2
    assert store.clear_cache() == 2
    assert store.get_cached("c") is None


def test_records_replace_same_fingerprint_and_limit():
    store, _ = _store(max_records=3)
    for i in range(5):
        store.add_record({"fingerprint": f"fp{i}", "verdict": "pass"})
    store.add_record({"fingerprint": "fp3", "verdict": "block"})
    records = store.records()
    assert len(records) == 3
    assert records[0] == {"fingerprint": "fp3", "verdict": "block", "time": records[0]["time"]}
    assert [r["fingerprint"] for r in records] == ["fp3", "fp4", "fp2"]


def test_allowlist():
    store, _ = _store()
    assert not store.is_allowed("/a.mkv", "/a.mkv|1|1")
    store.allow("/a.mkv", "/a.mkv|1|1")
    assert store.is_allowed("/a.mkv")
    assert store.is_allowed("/other.mkv", "/a.mkv|1|1")
    store.allow("/a.mkv")  # 同一路径不重复
    assert len(store.allowlist()) == 1
    assert store.disallow("/a.mkv")
    assert not store.disallow("/a.mkv")
    assert not store.is_allowed("/a.mkv", "/a.mkv|1|1")


def test_corrupted_data_is_ignored():
    data = {"cache": "oops", "records": {"x": 1}, "allowlist": [1, "a", {"path": "/b"}]}
    store = Store(data.get, data.__setitem__)
    assert store.get_cached("x") is None
    assert store.records() == []
    assert store.is_allowed("/b")
