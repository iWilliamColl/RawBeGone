"""市场元数据与模块边界检查（离线复现官方版本门禁的核心规则）。"""

import ast
import json
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PLUGIN_DIR = ROOT / "plugins.v3" / "rawbegone"
HOST_FREE_MODULES = ("probe.py", "subtitles.py", "lang.py", "detector.py", "store.py")


def _class_attr(name: str) -> str:
    tree = ast.parse((PLUGIN_DIR / "__init__.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "RawBeGone":
            for item in node.body:
                if isinstance(item, ast.Assign) and any(
                        isinstance(t, ast.Name) and t.id == name for t in item.targets):
                    return ast.literal_eval(item.value)
    raise AssertionError(f"未找到类属性 {name}")


def test_package_matches_plugin_class():
    package = json.loads((ROOT / "package.v3.json").read_text(encoding="utf-8"))
    meta = package["RawBeGone"]
    assert meta["version"] == _class_attr("plugin_version")
    assert meta["name"] == _class_attr("plugin_name")
    assert meta["description"] == _class_attr("plugin_desc")
    assert meta["author"] == _class_attr("plugin_author")
    assert meta["icon"] == _class_attr("plugin_icon")
    assert meta["system_version"] == ">=3.0.0"
    assert next(iter(meta["history"])) == f"v{meta['version']}"


def test_pyproject_has_no_dependencies():
    data = tomllib.loads((PLUGIN_DIR / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["dependencies"] == []
    assert data["project"]["requires-python"] == ">=3.14"


def test_detection_modules_do_not_import_host():
    for name in HOST_FREE_MODULES:
        tree = ast.parse((PLUGIN_DIR / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not any(alias.name.split(".")[0] == "app" for alias in node.names), name
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                assert (node.module or "").split(".")[0] != "app", name
