"""全局并发闸门：上限生效、超时文案、槽位释放、以及「闸门顺序」的回归。

为什么单独测：``ConcurrencyLimiter`` 是唯一挡在「框架无限 create_task」与
「上游配额」之间的东西（见 ``amiyabot/adapters/tencent/qqGuild`` 的
``create_package_task``）。它失效时不会报错，只会表现为「群里突然集体说人多」，
从日志里很难反推，所以这里把行为锁死。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest

from stellar.agent import Agent
from stellar.config import ConcurrencyConfig
from stellar.conversation.pipeline import ConcurrencyLimiter
from stellar.conversation.reply import ListReplyChannel
from stellar.core.contracts import ToolResult
from stellar.core.errors import ServiceBusy, SessionBusy, user_message
from tests.conftest import (
    FakeLLMClient,
    FakeToolSession,
    make_ctx,
    make_tool,
    text_response,
)

BUSY_HINT = "博士有点多"


# ---------------------------------------------------------------------------
# ConcurrencyLimiter 单元
# ---------------------------------------------------------------------------


async def test_limiter_caps_peak_concurrency() -> None:
    """6 个任务抢 2 个槽位：峰值必须停在 2，结束后计数归零。"""
    limiter = ConcurrencyLimiter(max_concurrent=2, wait_s=5.0)
    peak = 0

    async def worker() -> None:
        nonlocal peak
        async with limiter.enter():
            peak = max(peak, limiter.active)
            await asyncio.sleep(0.01)

    await asyncio.gather(*[worker() for _ in range(6)])

    assert peak == 2, "并发峰值不能超过 max_concurrent"
    assert limiter.active == 0
    assert limiter.waiting == 0


async def test_limiter_raises_service_busy_when_full() -> None:
    """槽位满且等待超时 → ServiceBusy；外层持有者不受影响，计数不泄漏。"""
    limiter = ConcurrencyLimiter(max_concurrent=1, wait_s=0.01)

    async with limiter.enter():
        with pytest.raises(ServiceBusy):
            async with limiter.enter():
                pytest.fail("不应该拿到第二个槽位")

        assert limiter.active == 1, "被拒的请求不能占用槽位"
        assert limiter.waiting == 0, "等待计数必须在超时路径上归零"

    assert limiter.active == 0


async def test_limiter_releases_slot_on_exception() -> None:
    """``yield`` 内部抛异常也要释放槽位，否则一次故障会永久吃掉一个并发额度。"""
    limiter = ConcurrencyLimiter(max_concurrent=1, wait_s=0.01)

    with pytest.raises(RuntimeError):
        async with limiter.enter():
            raise RuntimeError("boom")

    assert limiter.active == 0
    # 槽位真的还回来了：再拿一次应该成功
    async with limiter.enter():
        assert limiter.active == 1


def test_service_busy_has_user_facing_message() -> None:
    """ServiceBusy 必须有自己的文案，不能退化成 FALLBACK_MESSAGE。"""
    message = user_message(ServiceBusy())

    assert BUSY_HINT in message
    assert message != user_message(SessionBusy()), "两种忙的文案必须能区分"


def test_service_busy_and_session_busy_are_distinct() -> None:
    """两个异常互不继承：否则 await 顺序变了会互相吞掉 except 分支。"""
    assert not issubclass(ServiceBusy, SessionBusy)
    assert not issubclass(SessionBusy, ServiceBusy)


def test_concurrency_config_defaults_are_sane() -> None:
    """默认值不能是 0 或负数：那等于关掉闸门。"""
    cfg = ConcurrencyConfig()

    assert cfg.max_concurrent >= 1
    assert cfg.global_wait_s > 0
    assert cfg.queue_wait_s > 0


# ---------------------------------------------------------------------------
# 与 Pipeline 的集成
# ---------------------------------------------------------------------------


def _noop_session() -> FakeToolSession:
    return FakeToolSession(
        "fake",
        [make_tool("fake", "search")],
        {"search": ToolResult(text="{}")},
    )


async def test_pipeline_replies_busy_when_slots_full(
    make_agent: Callable[..., Agent],
    make_pipeline: Callable[..., Any],
    channel: ListReplyChannel,
) -> None:
    """全局槽位被占满时，另一条消息收到「人多」而不是「我在忙上一个」。"""
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow(messages: Any, tools: Any, timeout_s: float) -> Any:
        entered.set()
        await release.wait()
        return text_response("慢回答")

    limiter = ConcurrencyLimiter(max_concurrent=1, wait_s=0.01)
    agent = make_agent(FakeLLMClient([slow, text_response("第二个回答")]), [_noop_session()])
    pipeline = make_pipeline(agent, limiter=limiter, queue_wait_s=5.0)

    first = asyncio.create_task(pipeline.handle(make_ctx(user_id="u1")))
    await asyncio.wait_for(entered.wait(), timeout=2.0)

    # 不同用户 = 不同会话键，只可能撞全局闸门
    await pipeline.handle(make_ctx(user_id="u2", text="另一个人的问题"))

    assert any(BUSY_HINT in sent for sent in channel.sent), f"期望繁忙文案，实际 {channel.sent}"

    release.set()
    await asyncio.wait_for(first, timeout=2.0)

    assert limiter.active == 0


async def test_session_lock_is_outer_so_one_user_cannot_starve_slots(
    make_agent: Callable[..., Agent],
    make_pipeline: Callable[..., Any],
    channel: ListReplyChannel,
) -> None:
    """一个用户连发多条时，只占一个全局槽位。

    这条锁的是闸门**顺序**：``SessionGate`` 在外、``ConcurrencyLimiter`` 在内。
    若顺序反了，同一用户连发 2 条就会吃掉 2 个槽位（第二个卡在会话锁上干等），
    槽位一满，其他所有人都会收到「人多」——一个人的刷屏拖垮整台机器人。
    """
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow(messages: Any, tools: Any, timeout_s: float) -> Any:
        entered.set()
        await release.wait()
        return text_response("慢回答")

    limiter = ConcurrencyLimiter(max_concurrent=2, wait_s=0.05)
    agent = make_agent(
        FakeLLMClient([slow, slow, slow, text_response("并行回答")]),
        [_noop_session()],
    )
    pipeline = make_pipeline(agent, limiter=limiter, queue_wait_s=10.0)

    first = asyncio.create_task(pipeline.handle(make_ctx(user_id="u1")))
    await asyncio.wait_for(entered.wait(), timeout=2.0)
    assert limiter.active == 1

    # 同一用户的第二条：卡在会话锁上，不该占用全局槽位
    second = asyncio.create_task(pipeline.handle(make_ctx(user_id="u1", text="同一人的第二个问题")))
    await asyncio.sleep(0.05)
    assert limiter.active == 1, "同会话排队不应该占走全局槽位（闸门顺序反了会变成 2）"

    # 另一个人此时仍能拿到第二个槽位并行跑
    third = asyncio.create_task(pipeline.handle(make_ctx(user_id="u2", text="其他人的问题")))
    await asyncio.sleep(0.05)
    assert limiter.active == 2, "第二个槽位应该留给其他会话"

    release.set()
    await asyncio.wait_for(asyncio.gather(first, second, third), timeout=3.0)

    assert limiter.active == 0
    assert limiter.waiting == 0
