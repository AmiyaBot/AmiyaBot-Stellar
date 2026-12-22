"""插件纯逻辑分发与运行时调度测试。"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from stellar.config.models import PluginsConfig
from stellar.core.contracts import (
    AT_ONLY_TEXT,
    VOICE_ONLY_TEXT,
    PluginDispatcher,
    PluginReply,
    RequestContext,
)
from stellar.plugins.dispatcher import (
    HandlerCandidate,
    HandlerEntry,
    MessageSnapshot,
    handler_accepts_context,
    match_keywords,
    rank_candidates,
)
from stellar.plugins.legacy.api import Equal, LegacyHandlerSpec, PluginInstance
from stellar.plugins.legacy.message import Chain, Message
from stellar.plugins.manager import PluginManager
from stellar.plugins.runtime import PluginRuntime


def test_match_keywords_variants() -> None:
    assert match_keywords("hello", "say hello world") is True
    assert match_keywords(Equal("hello"), "hello") is True
    assert match_keywords(Equal("hello"), "hello world") is False
    assert match_keywords(re.compile(r"多少(合成)?玉"), "还差多少合成玉") is True
    assert match_keywords(["foo", Equal("bar"), re.compile(r"^baz\d+$")], "baz42") is True
    assert match_keywords(["foo", Equal("bar")], "other") is False


def test_handler_accepts_context_boundaries() -> None:
    amb_snap = MessageSnapshot("hi", "hi", "group", "g1", "ambient", is_direct=False, is_at=False, is_placeholder=False)
    dm_snap = MessageSnapshot("hi", "hi", "direct", "", "direct", is_direct=True, is_at=False, is_placeholder=False)
    grp_snap = MessageSnapshot("hi", "hi", "group", "g1", "mention", is_direct=False, is_at=True, is_placeholder=False)

    # 默认 check_prefix=None 不进 ambient，也不进 direct
    default_spec = LegacyHandlerSpec(func=lambda m: None)
    assert handler_accepts_context(default_spec, grp_snap) is True
    assert handler_accepts_context(default_spec, amb_snap) is False
    assert handler_accepts_context(default_spec, dm_snap) is False

    # check_prefix=False 且 allow_direct=True 都能匹配
    open_spec = LegacyHandlerSpec(func=lambda m: None, check_prefix=False, allow_direct=True)
    assert handler_accepts_context(open_spec, amb_snap) is True
    assert handler_accepts_context(open_spec, dm_snap) is True

    # direct_only=True 只匹配私聊
    dm_only = LegacyHandlerSpec(func=lambda m: None, check_prefix=False, direct_only=True)
    assert handler_accepts_context(dm_only, dm_snap) is True
    assert handler_accepts_context(dm_only, grp_snap) is False
    assert handler_accepts_context(dm_only, amb_snap) is False


def test_rank_candidates_order() -> None:
    def _cand(pid: str, prio: int, order: int, idx: int, weight: int) -> HandlerCandidate:
        entry = HandlerEntry(
            plugin_id=pid,
            plugin_priority=prio,
            load_order=order,
            handler_index=idx,
            spec=LegacyHandlerSpec(func=lambda m: None, level=weight),
        )
        return HandlerCandidate(entry=entry, weight=weight)

    ranked = rank_candidates([
        _cand("low-w", 99, 1, 0, 1),
        _cand("same-w-low-p", 1, 1, 0, 5),
        _cand("same-w-high-p-late", 10, 2, 0, 5),
        _cand("same-w-high-p-early", 10, 1, 0, 5),
    ])
    assert [c.entry.plugin_id for c in ranked] == [
        "same-w-high-p-early",
        "same-w-high-p-late",
        "same-w-low-p",
        "low-w",
    ]


def _setup_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plugin_files: dict[str, dict[str, str]]
) -> tuple[PluginManager, PluginRuntime]:
    monkeypatch.chdir(tmp_path)
    src_root = tmp_path / "plugins_src"
    for folder, files in plugin_files.items():
        pdir = src_root / folder
        pdir.mkdir(parents=True, exist_ok=True)
        for name, content in files.items():
            (pdir / name).write_text(content, encoding="utf-8")
    cfg = PluginsConfig(enabled=True, dirs=[str(src_root)], store_dir=str(tmp_path / "store"), handler_timeout_s=0.3)
    manager = PluginManager(cfg)
    asyncio.run(manager.load_all())
    runtime = PluginRuntime(manager, cfg)
    return manager, runtime


def test_runtime_dispatch_priority_placeholders_partial_send_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, runtime = _setup_runtime(
        tmp_path,
        monkeypatch,
        {
            "p_low": {
                "__init__.py": (
                    "from amiyabot import PluginInstance, Chain\n"
                    "bot = PluginInstance(name='Low', version='1.0', plugin_id='p-low', priority=1)\n"
                    "@bot.on_message(keywords='ping', check_prefix=False, level=1)\n"
                    "async def on_ping(data):\n"
                    "    return Chain(data).text('from-low')\n"
                ),
            },
            "p_high": {
                "__init__.py": (
                    "import asyncio\n"
                    "from amiyabot import PluginInstance, Chain\n"
                    "bot = PluginInstance(name='High', version='1.0', plugin_id='p-high', priority=5)\n"
                    "@bot.on_message(keywords='ping', check_prefix=False, level=1)\n"
                    "async def on_ping(data):\n"
                    "    return Chain(data).text('from-high')\n"
                    "@bot.on_message(keywords='silent', check_prefix=False)\n"
                    "async def on_silent(data):\n"
                    "    return None\n"
                    "@bot.on_message(keywords='partial', check_prefix=False)\n"
                    "async def on_partial(data):\n"
                    "    await data.send(Chain(data).text('first-part'))\n"
                    "    raise RuntimeError('boom after send')\n"
                    "@bot.on_message(keywords='slow', check_prefix=False)\n"
                    "async def on_slow(data):\n"
                    "    await asyncio.sleep(2)\n"
                    "    return 'too-late'\n"
                    "@bot.on_message(keywords='（只', check_prefix=False)\n"
                    "async def on_placeholder(data):\n"
                    "    return 'should-not-hit'\n"
                ),
            },
        },
    )
    assert isinstance(runtime, PluginDispatcher)
    assert runtime.has_ambient_handlers() is True

    async def _run() -> None:
        sent: list[PluginReply] = []

        async def _send(rep: PluginReply) -> None:
            sent.append(rep)

        # 全局单选：同 level 选 priority 更高的 p-high
        d1 = await runtime.dispatch(
            RequestContext(text="ping", raw_text="ping", user_id="u1", channel_id="g1", origin="ambient"),
            "ambient",
            send=_send,
        )
        assert d1.matched is True and d1.replied is True and d1.plugin_id == "p-high"
        assert [r.text for r in sent] == ["from-high"]

        # 占位文本不得误触发关键词
        d_ph = await runtime.dispatch(
            RequestContext(text=AT_ONLY_TEXT, raw_text=AT_ONLY_TEXT, user_id="u1", channel_id="g1", origin="mention"),
            "mention",
        )
        assert d_ph.matched is False and d_ph.replied is False

        d_vph = await runtime.dispatch(
            RequestContext(text=VOICE_ONLY_TEXT, raw_text="", user_id="u1", channel_id="g1", origin="mention"),
            "mention",
        )
        assert d_vph.matched is False

        # 返回 None → silent
        d_silent = await runtime.dispatch(
            RequestContext(text="silent", raw_text="silent", user_id="u1", channel_id="g1", origin="mention"),
            "mention",
        )
        assert d_silent.matched is True and d_silent.silent is True and d_silent.replied is False

        # 已发出部分回复后抛异常 → failed=True 且保留 replied=True
        sent.clear()
        d_partial = await runtime.dispatch(
            RequestContext(text="partial", raw_text="partial", user_id="u1", channel_id="g1", origin="mention"),
            "mention",
            send=_send,
        )
        assert d_partial.failed is True and d_partial.replied is True
        assert [r.text for r in d_partial.replies] == ["first-part"]
        assert [r.text for r in sent] == ["first-part"]

        # 超时 → failed=True 且 replied=False
        d_slow = await runtime.dispatch(
            RequestContext(text="slow", raw_text="slow", user_id="u1", channel_id="g1", origin="mention"),
            "mention",
        )
        assert d_slow.failed is True and d_slow.replied is False

        # 无候选 → no_match
        d_none = await runtime.dispatch(
            RequestContext(text="nothing-matches", raw_text="nothing-matches", user_id="u1", channel_id="g1"),
            "mention",
        )
        assert d_none.matched is False and d_none.replied is False and d_none.failed is False

    try:
        asyncio.run(_run())
    finally:
        asyncio.run(manager.aclose())


def test_verify_exception_marks_failed_without_crashing() -> None:
    bot = PluginInstance("V", "1.0", "verify-err")

    async def bad_verify(data: Message) -> bool:
        raise ValueError("verify error")

    @bot.on_message(verify=bad_verify, check_prefix=False)
    async def _(data: Message) -> Chain:
        return Chain(data).text("unreachable")

    class _FakeMgr:
        def loaded_records(self):
            from stellar.core.contracts import PluginInfo
            from stellar.plugins.registry import PluginRecord

            return [PluginRecord(info=PluginInfo(plugin_id="verify-err", name="V", version="1.0"), instance=bot)]

    rt = PluginRuntime(_FakeMgr(), PluginsConfig(enabled=True))  # type: ignore[arg-type]
    dec = asyncio.run(
        rt.dispatch(RequestContext(text="hi", raw_text="hi", user_id="u1", channel_id="g1"), "mention")
    )
    assert dec.matched is True and dec.failed is True and dec.replied is False
