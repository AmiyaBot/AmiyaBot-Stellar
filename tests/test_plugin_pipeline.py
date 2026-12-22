"""插件与 Pipeline / 触发判定集成测试：优先触发、旁听解耦、静默期、按钮跳过与异常语义。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from stellar.config import (
    AgentConfig,
    AmbientConfig,
    BehaviorConfig,
    BotConfig,
    LLMConfig,
    MemoryConfig,
    ReplyConfig,
)
from stellar.conversation.control import GroupControl
from stellar.conversation.memory import SessionMemory
from stellar.conversation.pipeline import ConcurrencyLimiter, Pipeline, SessionGate
from stellar.conversation.trigger import TRIGGER_AMBIENT, TRIGGER_IGNORE, build_context, classify
from stellar.core.contracts import InteractionResponder, PluginDecision, PluginReply, RequestContext
from stellar.core.journal import MODE_ANSWER, MODE_PLUGIN, STATUS_ERROR, STATUS_OK, ReplyJournal
from tests.conftest import FakeLLMClient, FakeToolProvider, ListReplyChannel, text_response


class _FakeDispatcher:
    def __init__(self, handler_fn: Any, *, ambient: bool = True) -> None:
        self._fn = handler_fn
        self._ambient = ambient
        self.calls: list[tuple[RequestContext, str]] = []

    def has_ambient_handlers(self) -> bool:
        return self._ambient

    async def dispatch(self, ctx: RequestContext, trigger: str, *, send=None) -> PluginDecision:
        self.calls.append((ctx, trigger))
        return await self._fn(ctx, trigger, send)


class _StubResponder:
    async def send_interaction(self, text: str, images=(), buttons=(), at: bool = False, sticker: str = "") -> None:
        return None


def _make_pipeline(
    tmp_path: Path,
    *,
    plugins: Any,
    llm_responses: list[Any] | None = None,
    control: GroupControl | None = None,
) -> tuple[Pipeline, FakeLLMClient, ListReplyChannel, ReplyJournal, SessionMemory]:
    from stellar.agent import Agent, PromptBuilder

    llm = FakeLLMClient()
    for resp in llm_responses or []:
        llm.push(resp)
    agent = Agent(
        llm=llm,
        provider=FakeToolProvider(),
        prompt=PromptBuilder(BehaviorConfig()),
        cfg=AgentConfig(),
        llm_cfg=LLMConfig(),
    )
    memory = SessionMemory(MemoryConfig())
    channel = ListReplyChannel()
    journal = ReplyJournal(capacity=50, path=tmp_path / "journal.jsonl")
    pipeline = Pipeline(
        agent=agent,
        memory=memory,
        gate=SessionGate(),
        channel=channel,
        reply_cfg=ReplyConfig(),
        bot_cfg=BotConfig(),
        limiter=ConcurrencyLimiter(max_concurrent=2, wait_s=1.0),
        control=control or GroupControl(),
        journal=journal,
        plugins=plugins,
    )
    return pipeline, llm, channel, journal, memory


def test_plugin_hit_skips_llm_and_memory_while_miss_falls_back_to_agent(tmp_path: Path) -> None:
    async def _fn(ctx: RequestContext, trigger: str, send):
        if ctx.raw_text == "早安":
            rep = PluginReply(text="早安博士", at=True)
            await send(rep)
            return PluginDecision(matched=True, replied=True, plugin_id="talking", handler="h1", replies=[rep])
        return PluginDecision()

    dispatcher = _FakeDispatcher(_fn)
    pipeline, llm, channel, journal, memory = _make_pipeline(
        tmp_path, plugins=dispatcher, llm_responses=[text_response("AI 回答")]
    )

    async def _run() -> None:
        # 命中插件：不调用 LLM、不写会话记忆、记录模式为 MODE_PLUGIN
        ctx_hit = RequestContext(
            text="早安", raw_text="早安", user_id="u1", channel="group", channel_id="g1", origin="mention"
        )
        await pipeline.handle(ctx_hit)
        assert len(llm.calls) == 0
        assert channel.sent == ["早安博士"]
        assert memory.snapshot("group:g1:u1") == []
        items, _ = journal.summaries()
        assert items[0]["mode"] == MODE_PLUGIN and items[0]["status"] == STATUS_OK

        # 内置命令优先于插件：/help 必须走宿主，不进插件
        ctx_cmd = RequestContext(
            text="/help", raw_text="/help", user_id="u1", channel="group", channel_id="g1", origin="mention"
        )
        await pipeline.handle(ctx_cmd)
        assert len(dispatcher.calls) == 1

        # 未命中插件：走 Agent
        ctx_miss = RequestContext(
            text="今天天气", raw_text="今天天气", user_id="u1", channel="group", channel_id="g1", origin="mention"
        )
        await pipeline.handle(ctx_miss)
        assert len(llm.calls) == 1
        assert channel.sent[-1] == "AI 回答"
        items, _ = journal.summaries()
        assert items[0]["mode"] == MODE_ANSWER

    try:
        asyncio.run(_run())
    finally:
        journal.close()


def test_button_interaction_skips_plugins_and_quoted_text_isolated(tmp_path: Path) -> None:
    seen_raw_texts: list[str] = []

    async def _fn(ctx: RequestContext, trigger: str, send):
        seen_raw_texts.append(ctx.raw_text)
        return PluginDecision()

    dispatcher = _FakeDispatcher(_fn)
    pipeline, llm, _, journal, _ = _make_pipeline(
        tmp_path, plugins=dispatcher, llm_responses=[text_response("点按钮回复"), text_response("引用回复")]
    )

    class _InteractionCtx(_StubResponder):
        pass

    assert isinstance(_InteractionCtx(), InteractionResponder)

    async def _run() -> None:
        # 按钮点击：ctx.raw 是 InteractionResponder，直接跳过插件
        btn_ctx = RequestContext(
            text="早安", raw_text="早安", user_id="u1", channel="group", channel_id="g1",
            origin="mention", raw=_InteractionCtx(),
        )
        await pipeline.handle(btn_ctx)
        assert dispatcher.calls == []
        assert len(llm.calls) == 1

        # 带引用消息：ctx.raw_text 绝不含引用块内容
        quoted_ctx = RequestContext(
            text="看看这个", raw_text="看看这个", quoted_text="早安", quoted_sender="甲",
            user_id="u1", channel="group", channel_id="g1", origin="mention",
        )
        await pipeline.handle(quoted_ctx)
        assert seen_raw_texts == ["看看这个"]

    try:
        asyncio.run(_run())
    finally:
        journal.close()


def test_partial_send_error_does_not_fallback_while_unreplied_error_falls_back(tmp_path: Path) -> None:
    async def _fn(ctx: RequestContext, trigger: str, send):
        if ctx.raw_text == "partial":
            rep = PluginReply(text="先发一段")
            await send(rep)
            return PluginDecision(
                matched=True, replied=True, failed=True, plugin_id="p1", handler="h1", replies=[rep]
            )
        return PluginDecision(matched=True, failed=True, plugin_id="p1", handler="h2")

    pipeline, llm, channel, journal, _ = _make_pipeline(
        tmp_path, plugins=_FakeDispatcher(_fn), llm_responses=[text_response("Agent 接管")]
    )

    async def _run() -> None:
        # 已部分发出后异常：不再回退 Agent，不发兜底句
        await pipeline.handle(
            RequestContext(text="partial", raw_text="partial", user_id="u1", channel="group", channel_id="g1")
        )
        assert len(llm.calls) == 0
        assert channel.sent == ["先发一段"]
        items, _ = journal.summaries()
        assert items[0]["mode"] == MODE_PLUGIN and items[0]["status"] == STATUS_ERROR

        # 未发任何回复异常：记录后由 Agent 接管，不向群发兜底句
        await pipeline.handle(
            RequestContext(text="err", raw_text="err", user_id="u1", channel="group", channel_id="g1")
        )
        assert len(llm.calls) == 1
        assert channel.sent[-1] == "Agent 接管"

    try:
        asyncio.run(_run())
    finally:
        journal.close()


def test_ambient_plugin_decoupled_from_ambient_enabled_and_respects_silence(tmp_path: Path) -> None:
    # 关闭 AI 旁听但允许无 @ 插件时，普通群消息也能被 classify 放行
    msg = SimpleNamespace(
        text="兔兔早安", user_id="u1", nickname="博士", channel_id="g1", guild_id="",
        message_id="m1", is_direct=False, is_at=False, is_self=False, is_bot=False,
    )
    assert classify(msg, BotConfig(), AmbientConfig(enabled=False), allow_unmentioned_plugins=False) == TRIGGER_IGNORE
    assert classify(msg, BotConfig(), AmbientConfig(enabled=False), allow_unmentioned_plugins=True) == TRIGGER_AMBIENT
    built = build_context(msg, BotConfig(prefix="/"), TRIGGER_AMBIENT)
    assert built is not None and built.raw_text == "兔兔早安"

    async def _fn(ctx: RequestContext, trigger: str, send):
        rep = PluginReply(text="早安")
        await send(rep)
        return PluginDecision(matched=True, replied=True, plugin_id="talking", handler="h1", replies=[rep])

    control = GroupControl()
    pipeline, _, channel, journal, _ = _make_pipeline(
        tmp_path, plugins=_FakeDispatcher(_fn), control=control
    )

    async def _run() -> None:
        # 群静默期内，无 @ 插件也必须被拦下
        control.silence("g1", 60.0)
        assert await pipeline.try_plugin_ambient(built) is False
        assert channel.sent == []

        # 解除静默后正常响应并记 journal
        control.resume("g1")
        assert await pipeline.try_plugin_ambient(built) is True
        assert channel.sent == ["早安"]
        items, _ = journal.summaries()
        assert items[0]["mode"] == MODE_PLUGIN and items[0]["origin"] == "ambient"

    try:
        asyncio.run(_run())
    finally:
        journal.close()
