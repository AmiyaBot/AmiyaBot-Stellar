"""旧插件兼容层离线集成测试：talking/calculator 样板、钩子、配置降级与定时任务。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from stellar.config.models import PluginsConfig
from stellar.core.contracts import PluginReply, RequestContext
from stellar.plugins.legacy.config import PluginConfigStore
from stellar.plugins.legacy.hooks import event_bus
from stellar.plugins.manager import PluginManager
from stellar.plugins.runtime import PluginRuntime


def test_talking_and_calculator_style_plugins_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """不打桩 shim：通过真实 ``LegacyPluginLoader`` 与 ``shims/`` 运行 talking 与 calculator 样板。"""
    monkeypatch.chdir(tmp_path)
    src = tmp_path / "plugins_src"

    # 1) 复刻 talking 形态：子类化 + YAML 默认配置 + verify 3 元组 keypoint + 本地图片 + Chain.html 降级
    talking = src / "talking"
    talking.mkdir(parents=True)
    (talking / "pic.png").write_bytes(b"png-bytes")
    (talking / "config_default.yaml").write_text(
        "configs:\n"
        "  - keyword: 早安\n"
        "    reply: '早安，{nickname}'\n"
        "    is_at: true\n"
        "  - keyword: 发图\n"
        "    reply: local_pic\n"
        "    is_at: false\n",
        encoding="utf-8",
    )
    (talking / "__init__.py").write_text("from .main import bot\n", encoding="utf-8")
    (talking / "main.py").write_text(
        "import os\n"
        "from amiyabot import Message, Chain\n"
        "from core import AmiyaBotPluginInstance\n"
        "curr_dir = os.path.dirname(__file__)\n"
        "class TalkPlugin(AmiyaBotPluginInstance):\n"
        "    def install(self):\n"
        "        self.installed_flag = True\n"
        "bot = TalkPlugin(\n"
        "    name='自定义回复', version='1.8', plugin_id='amiyabot-talking', priority=2,\n"
        "    global_config_default=f'{curr_dir}/config_default.yaml',\n"
        ")\n"
        "async def check_talk(data: Message):\n"
        "    for item in bot.get_config('configs'):\n"
        "        if item['keyword'] == data.text:\n"
        "            return True, 5, [item['reply'], item['is_at']]\n"
        "@bot.on_message(verify=check_talk, check_prefix=False, allow_direct=True)\n"
        "async def _(data: Message):\n"
        "    reply, is_at = data.verify.keypoint\n"
        "    if reply == 'local_pic':\n"
        "        return Chain(data, at=is_at).image(f'{curr_dir}/pic.png').html('https://example.com/p')\n"
        "    return Chain(data, at=is_at).text(reply.replace('{nickname}', data.nickname))\n",
        encoding="utf-8",
    )

    # 2) 复刻 calculator 形态：from core import Message, Chain + core.util.extract_time + data.wait 不支持
    calc = src / "calculator"
    calc.mkdir(parents=True)
    (calc / "__init__.py").write_text("from .main import bot\n", encoding="utf-8")
    (calc / "main.py").write_text(
        "import re\n"
        "from amiyabot import PluginInstance\n"
        "from core import Message, Chain\n"
        "bot = PluginInstance(name='计算器', version='1.5', plugin_id='amiyabot-calc', priority=1)\n"
        "@bot.on_message(keywords=re.compile(r'^计算\\s*(.*)'), check_prefix=False, level=3)\n"
        "async def _(data: Message):\n"
        "    import core.util\n"
        "    arg = data.text_original.replace('计算', '', 1).strip()\n"
        "    if not arg:\n"
        "        await data.wait(Chain(data).text('请给日期'))\n"
        "    ts = core.util.extract_time(arg)\n"
        "    return Chain(data).text(f'解析日期:{ts[0].tm_year}-{ts[0].tm_mon}-{ts[0].tm_mday}')\n",
        encoding="utf-8",
    )

    # 3) 缺失兼容模块应明确报错且不拖垮前面两个插件
    missing_mod = src / "bad_shim"
    missing_mod.mkdir(parents=True)
    (missing_mod / "__init__.py").write_text(
        "import core.nonexistent\n",
        encoding="utf-8",
    )

    cfg = PluginsConfig(enabled=True, dirs=[str(src)], store_dir=str(tmp_path / "store"))
    manager = PluginManager(cfg)
    infos = asyncio.run(manager.load_all())

    by_id = {info.plugin_id: info for info in infos}
    assert by_id["amiyabot-talking"].state == "loaded"
    assert by_id["amiyabot-calc"].state == "loaded"
    assert any(info.state == "failed" and "缺少兼容模块 core.nonexistent" in info.error for info in infos)

    runtime = PluginRuntime(manager, cfg)

    async def _run() -> None:
        sent: list[PluginReply] = []

        async def _send(rep: PluginReply) -> None:
            sent.append(rep)

        # talking 文本回复
        d1 = await runtime.dispatch(
            RequestContext(text="早安", raw_text="早安", user_id="u1", nickname="博士", channel_id="g1"),
            "ambient",
            send=_send,
        )
        assert d1.replied is True and d1.plugin_id == "amiyabot-talking"
        assert sent[0].text == "早安，博士" and sent[0].at is True

        # talking 本地图片 + html 降级
        sent.clear()
        d2 = await runtime.dispatch(
            RequestContext(text="发图", raw_text="发图", user_id="u1", channel_id="g1"),
            "ambient",
            send=_send,
        )
        assert d2.replied is True
        assert sent[0].images == [str((talking / "pic.png").resolve())]
        assert "https://example.com/p" in sent[0].text

        # calculator 带日期 + 延迟 import core.util
        sent.clear()
        d3 = await runtime.dispatch(
            RequestContext(text="计算 2027-01-05", raw_text="计算 2027-01-05", user_id="u1", channel_id="g1"),
            "mention",
            send=_send,
        )
        assert d3.replied is True and d3.plugin_id == "amiyabot-calc"
        assert sent[0].text == "解析日期:2027-1-5"

        # calculator 无参触发 data.wait → 显式 failed
        d4 = await runtime.dispatch(
            RequestContext(text="计算", raw_text="计算", user_id="u1", channel_id="g1"),
            "mention",
        )
        assert d4.failed is True and d4.replied is False

    try:
        asyncio.run(_run())
    finally:
        asyncio.run(manager.aclose())


def test_hooks_multi_send_and_timed_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    src = tmp_path / "plugins_src"
    pdir = src / "hooks_demo"
    pdir.mkdir(parents=True)
    (pdir / "__init__.py").write_text(
        "from amiyabot import Chain\n"
        "from core import AmiyaBotPluginInstance, event_bus\n"
        "bot = AmiyaBotPluginInstance(name='Hooks', version='1.0', plugin_id='hooks-demo')\n"
        "ticks = []\n"
        "@bot.message_created\n"
        "async def on_created(data):\n"
        "    if data.text == 'rewrite':\n"
        "        data.text = 'rewritten'\n"
        "@bot.message_before_handle\n"
        "async def on_before(data):\n"
        "    if data.text == 'block-me':\n"
        "        return False\n"
        "@bot.on_message(keywords='multi', check_prefix=False)\n"
        "async def on_multi(data):\n"
        "    await data.send(Chain(data).text('part-1'))\n"
        "    await event_bus.publish('demo.hit', data.text)\n"
        "    return Chain(data).text('part-2')\n"
        "@bot.timed_task(each=0.05, run_when_added=True)\n"
        "async def on_tick():\n"
        "    ticks.append(1)\n",
        encoding="utf-8",
    )

    bus_hits: list[str] = []
    event_bus.subscribe("demo.hit", lambda txt: bus_hits.append(txt))

    cfg = PluginsConfig(enabled=True, dirs=[str(src)], store_dir=str(tmp_path / "store"))
    manager = PluginManager(cfg)
    runtime = PluginRuntime(manager, cfg)

    async def _run() -> None:
        await manager.load_all()
        await asyncio.sleep(0.08)

        # before_handle 返回 False → silent
        d_blk = await runtime.dispatch(
            RequestContext(text="block-me", raw_text="block-me", user_id="u1", channel_id="g1"),
            "mention",
        )
        assert d_blk.silent is True and d_blk.replied is False

        # 多段 data.send + 返回值 + event_bus
        sent: list[PluginReply] = []

        async def _send(rep: PluginReply) -> None:
            sent.append(rep)

        d_multi = await runtime.dispatch(
            RequestContext(text="multi", raw_text="multi", user_id="u1", channel_id="g1"),
            "mention",
            send=_send,
        )
        assert d_multi.replied is True
        assert [r.text for r in sent] == ["part-1", "part-2"]
        assert bus_hits == ["multi"]

        rec = manager.get("hooks-demo")
        assert rec is not None and rec.info.handled_count == 1
        assert len(sys_ticks(rec)) >= 1
        await manager.aclose()

    def sys_ticks(rec) -> list[int]:
        import sys

        mod = next(m for k, m in sys.modules.items() if k.endswith(rec.slug))
        return mod.ticks

    try:
        asyncio.run(_run())
    finally:
        event_bus.unsubscribe("demo.hit")


def test_plugin_config_store_corruption_upgrade_and_channel(tmp_path: Path) -> None:
    store = PluginConfigStore(
        "cfg-demo",
        "1.0",
        global_default={"a": 1, "b": "x"},
        channel_default={"enabled": True},
        store_dir=tmp_path,
    )
    assert store.get_config("a") == 1
    assert store.get_config("enabled", channel_id="g1") is True
    store.set_config("enabled", False, channel_id="g1")
    assert store.get_config("enabled", channel_id="g1") is False

    # 损坏 YAML 自动重置为默认值，不抛异常
    store.path.write_text(":::bad yaml[[[", encoding="utf-8")
    recovered = PluginConfigStore(
        "cfg-demo",
        "1.1",
        global_default={"a": 1, "b": "x", "c": 9},
        store_dir=tmp_path,
    )
    assert recovered.get_config("a") == 1 and recovered.get_config("c") == 9


def test_stage4_database_resource_network_and_threadpool_shims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C 级兼容垫片：按 store_dir 隔离的 SQLite、arknightsGameData、httpRequests 与 threadPool。"""
    monkeypatch.chdir(tmp_path)
    src = tmp_path / "plugins_src"
    c_dir = src / "c_demo"
    c_dir.mkdir(parents=True)
    (c_dir / "__init__.py").write_text(
        "from amiyabot import Chain, PluginInstance\n"
        "from core.database.user import UserInfo\n"
        "from core.resource.arknightsGameData import ArknightsGameData\n"
        "from core.util.threadPool import run_in_thread_pool\n"
        "from amiyabot.network.httpRequests import http_requests\n"
        "bot = PluginInstance(name='C-Demo', version='1.0', plugin_id='c-demo')\n"
        "@bot.on_message(keywords='dbtest', check_prefix=False)\n"
        "async def on_db(data):\n"
        "    assert hasattr(http_requests, 'get')\n"
        "    assert ArknightsGameData.version == ''\n"
        "    val = await run_in_thread_pool(lambda x: x + 1, 41)\n"
        "    UserInfo.set_meta_value(data.user_id, 'score', {'v': val})\n"
        "    loaded = UserInfo.get_meta_value(data.user_id, 'score')\n"
        "    return Chain(data).text(f\"score={loaded['v']}\")\n",
        encoding="utf-8",
    )

    store_dir = tmp_path / "isolated_store"
    cfg = PluginsConfig(enabled=True, dirs=[str(src)], store_dir=str(store_dir))
    manager = PluginManager(cfg)
    runtime = PluginRuntime(manager, cfg)

    async def _run() -> None:
        infos = await manager.load_all()
        assert infos[0].state == "loaded"
        sent: list[PluginReply] = []

        async def _send(rep: PluginReply) -> None:
            sent.append(rep)

        dec = await runtime.dispatch(
            RequestContext(text="dbtest", raw_text="dbtest", user_id="u99", channel_id="g1"),
            "mention",
            send=_send,
        )
        assert dec.replied is True and sent[0].text == "score=42"
        assert (store_dir / "state" / "legacy_db" / "amiya_user.db").is_file()
        await manager.aclose()

    asyncio.run(_run())
