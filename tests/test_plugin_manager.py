"""插件管理器与隔离加载器测试：剪枝扫描、生命周期、409 零执行预检、热替换与线程桥接。"""

from __future__ import annotations

import asyncio
import io
import sys
import threading
import types
import zipfile
from pathlib import Path

import pytest

from stellar.config.models import PluginsConfig
from stellar.plugins.legacy.loader import LegacyPluginLoader
from stellar.plugins.manager import PluginManager


class _Req:
    def __init__(self, plugin_id: str, version: str = "") -> None:
        self.plugin_id = plugin_id
        self.version = version


class _DummyBot:
    def __init__(
        self,
        name: str,
        version: str,
        plugin_id: str,
        priority: int = 1,
        requirements=None,
        log_events: list[str] | None = None,
    ) -> None:
        self.name = name
        self.version = version
        self.plugin_id = plugin_id
        self.priority = priority
        self.requirements = requirements or []
        self._events = log_events

    def install(self) -> None:
        if self._events is not None:
            self._events.append(f"install:{self.plugin_id}")

    def load(self) -> None:
        if self._events is not None:
            self._events.append(f"load:{self.plugin_id}")

    def uninstall(self) -> None:
        if self._events is not None:
            self._events.append(f"uninstall:{self.plugin_id}")


def _zip_bytes(entries: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in entries.items():
            zf.writestr(name, text.encode("utf-8"))
    return buf.getvalue()


def _install_fake_shims(monkeypatch: pytest.MonkeyPatch, events: list[str]) -> None:
    pkg_shims = types.ModuleType("stellar.plugins.legacy.shims")
    pkg_shims.__path__ = []
    amiyabot_mod = types.ModuleType("stellar.plugins.legacy.shims.amiyabot")
    amiyabot_mod.PluginInstance = lambda **kw: _DummyBot(log_events=events, **kw)
    core_mod = types.ModuleType("stellar.plugins.legacy.shims.core")
    core_mod.Requirement = _Req
    core_mod.AmiyaBotPluginInstance = lambda **kw: _DummyBot(log_events=events, **kw)
    core_util = types.ModuleType("stellar.plugins.legacy.shims.core.util")
    core_util.ping = lambda: "shim-ok"
    core_mod.util = core_util
    monkeypatch.setitem(sys.modules, "stellar.plugins.legacy.shims", pkg_shims)
    monkeypatch.setitem(sys.modules, "stellar.plugins.legacy.shims.amiyabot", amiyabot_mod)
    monkeypatch.setitem(sys.modules, "stellar.plugins.legacy.shims.core", core_mod)
    monkeypatch.setitem(sys.modules, "stellar.plugins.legacy.shims.core.util", core_util)


def test_loader_isolates_namespace_sys_path_and_deferred_imports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    events: list[str] = []
    _install_fake_shims(monkeypatch, events)

    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir()
    (plugin_dir / "helper.py").write_text("VALUE = 42\n", encoding="utf-8")
    (plugin_dir / "main.py").write_text(
        "from amiyabot import PluginInstance\n"
        "from helper import VALUE\n"
        "bot = PluginInstance(name='Demo', version='1.0', plugin_id='demo-p')\n"
        "def lazy_check():\n"
        "    import core.util\n"
        "    return (core.util.ping(), VALUE)\n",
        encoding="utf-8",
    )
    (plugin_dir / "__init__.py").write_text("from .main import bot, lazy_check\n", encoding="utf-8")

    sys_path_before = list(sys.path)
    amiyabot_before = sys.modules.get("amiyabot")
    core_before = sys.modules.get("core")
    loader = LegacyPluginLoader()
    mod = loader.load(plugin_dir, "demo_slug")
    try:
        assert sys.path == sys_path_before
        assert sys.modules.get("amiyabot") is amiyabot_before
        assert sys.modules.get("core") is core_before
        assert isinstance(mod.bot, _DummyBot)
        assert mod.bot.plugin_id == "demo-p"
        assert mod.lazy_check() == ("shim-ok", 42)
    finally:
        loader.unload("demo_slug")

    assert not any(k.startswith("stellar_plugins.demo_slug") for k in sys.modules)


def test_manager_scan_pruning_priority_deps_and_failure_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    events: list[str] = []
    _install_fake_shims(monkeypatch, events)

    dev_root = tmp_path / "pluginsDev"
    src_root = dev_root / "src"

    # 父插件目录和 builder 子目录都含 __init__.py，扫描必须剪枝跳过 builder
    gd = src_root / "arknights" / "arknightsGameData"
    (gd / "builder").mkdir(parents=True)
    (gd / "__init__.py").write_text(
        "from amiyabot import PluginInstance\n"
        "bot = PluginInstance(name='GameData', version='2.0', plugin_id='gamedata', priority=10)\n",
        encoding="utf-8",
    )
    (gd / "builder" / "__init__.py").write_text(
        "from amiyabot import PluginInstance\n"
        "bot = PluginInstance(name='BuilderShouldSkip', version='1.0', plugin_id='builder-dup')\n",
        encoding="utf-8",
    )

    # 依赖缺失插件
    dep_miss = src_root / "need_missing"
    dep_miss.mkdir(parents=True)
    (dep_miss / "__init__.py").write_text(
        "from amiyabot import PluginInstance\n"
        "from core import Requirement\n"
        "bot = PluginInstance(name='MissDep', version='1.0', plugin_id='miss-dep', "
        "requirements=[Requirement('no-such-plugin', '1.0')])\n",
        encoding="utf-8",
    )

    # 低权重但先扫到的插件 + 同 id 冲突插件 + 运行报错插件
    low = src_root / "alpha"
    low.mkdir(parents=True)
    (low / "__init__.py").write_text(
        "from amiyabot import PluginInstance\n"
        "bot = PluginInstance(name='Alpha', version='1.0', plugin_id='alpha', priority=1)\n",
        encoding="utf-8",
    )
    dup = src_root / "alpha_dup"
    dup.mkdir(parents=True)
    (dup / "__init__.py").write_text(
        "from amiyabot import PluginInstance\n"
        "bot = PluginInstance(name='AlphaDup', version='1.1', plugin_id='alpha', priority=5)\n",
        encoding="utf-8",
    )
    broken = src_root / "broken"
    broken.mkdir(parents=True)
    (broken / "__init__.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")

    cfg = PluginsConfig(enabled=True, dirs=[str(dev_root)], store_dir=str(tmp_path / "data" / "plugins"))
    manager = PluginManager(cfg)
    infos = asyncio.run(manager.load_all())

    ids = [item.plugin_id for item in infos]
    assert "builder-dup" not in ids
    # priority 倒序：gamedata(10) 在 alpha(1) 前
    assert ids.index("gamedata") < ids.index("alpha")

    by_id = {item.plugin_id: item for item in infos}
    assert by_id["gamedata"].state == "loaded"
    assert by_id["alpha"].state == "loaded"
    assert by_id["miss-dep"].state == "missing_dependency"
    assert "no-such-plugin" in by_id["miss-dep"].error
    assert any(item.state == "failed" and item.error == "duplicate plugin_id" for item in infos)
    assert any(item.state == "failed" and "boom" in item.error for item in infos)

    # 生命周期严格按 install(priority降序) → load
    assert events == [
        "install:gamedata",
        "install:alpha",
        "load:gamedata",
        "load:alpha",
    ]
    asyncio.run(manager.aclose())
    assert "uninstall:gamedata" in events and "uninstall:alpha" in events


def test_upload_409_zero_execution_and_hot_replace_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    events: list[str] = []
    _install_fake_shims(monkeypatch, events)

    cfg = PluginsConfig(enabled=True, dirs=[], store_dir=str(tmp_path / "store"))
    manager = PluginManager(cfg)

    v1 = _zip_bytes(
        {
            "__init__.py": "from .main import bot\n",
            "main.py": (
                "from amiyabot import PluginInstance\n"
                "bot = PluginInstance(name='Talk', version='1.0', plugin_id='talk-p')\n"
            ),
        }
    )

    async def _scenario() -> None:
        manager.bind_loop(asyncio.get_running_loop())
        res1 = await manager.upload_zip(v1, "talk-1.0.zip")
        assert res1.ok is True and res1.plugin_id == "talk-p"

        marker = tmp_path / "executed_marker.txt"
        v2_conflict = _zip_bytes(
            {
                "__init__.py": "from .main import bot\n",
                "main.py": (
                    f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n"
                    "from amiyabot import PluginInstance\n"
                    "bot = PluginInstance(name='Talk', version='2.0', plugin_id='talk-p')\n"
                ),
            }
        )
        res_409 = await manager.upload_zip(v2_conflict, "talk-2.0.zip", replace=False)
        assert res_409.ok is False and res_409.conflict is True and res_409.plugin_id == "talk-p"
        assert not marker.exists(), "409 预检不得执行新包顶层代码"

        # 替换时新版本初始化抛异常：必须保留 v1
        v2_broken = _zip_bytes(
            {
                "__init__.py": "from .main import bot\n",
                "main.py": (
                    "from amiyabot import PluginInstance\n"
                    "bot = PluginInstance(name='Talk', version='2.0', plugin_id='talk-p')\n"
                    "raise RuntimeError('bad v2')\n"
                ),
            }
        )
        res_fail = await manager.upload_zip(v2_broken, "talk-2.0.zip", replace=True)
        assert res_fail.ok is False
        assert manager.get("talk-p") is not None
        assert manager.get("talk-p").info.version == "1.0"

        # 合法 replace=True 成功替换
        v2_ok = _zip_bytes(
            {
                "__init__.py": "from .main import bot\n",
                "main.py": (
                    "from amiyabot import PluginInstance\n"
                    "bot = PluginInstance(name='Talk', version='2.0', plugin_id='talk-p')\n"
                ),
            }
        )
        res_ok = await manager.upload_zip(v2_ok, "talk-2.0.zip", replace=True)
        assert res_ok.ok is True
        assert manager.get("talk-p").info.version == "2.0"
        await manager.aclose()

    asyncio.run(_scenario())


def test_upload_zip_sync_bridges_from_worker_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    events: list[str] = []
    _install_fake_shims(monkeypatch, events)

    cfg = PluginsConfig(enabled=True, dirs=[], store_dir=str(tmp_path / "store"))
    manager = PluginManager(cfg)
    raw = _zip_bytes(
        {
            "__init__.py": (
                "from amiyabot import PluginInstance\n"
                "bot = PluginInstance(name='Bridge', version='1.0', plugin_id='bridge-p')\n"
            ),
        }
    )

    async def _run() -> None:
        manager.bind_loop(asyncio.get_running_loop())
        out: list = []

        def _worker() -> None:
            out.append(manager.upload_zip_sync(raw, "bridge.zip"))

        t = threading.Thread(target=_worker)
        t.start()
        while t.is_alive():
            await asyncio.sleep(0.01)
        t.join()
        assert len(out) == 1 and out[0].ok is True and out[0].plugin_id == "bridge-p"
        await manager.aclose()

    asyncio.run(_run())
