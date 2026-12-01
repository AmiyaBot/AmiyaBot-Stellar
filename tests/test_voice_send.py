"""语音出向：本地 wav 交给 ``Chain.voice``，由框架转 silk 并直传。

amiyabot 2.2.0 起框架支持把语音也纳入「下载 → 直传」（``download_media_types``），
所以这里只验证三件事：确实把 Voice 交给了 Chain、框架没发出去时要能被发现、
失败不能影响已经发出的正文。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from stellar.config import ReplyConfig
from stellar.core.errors import StellarError
from stellar.integrations.qq.channel import AmiyaBotReplyChannel
from tests.conftest import make_ctx


class FakeRaw:
    """鸭子类型的框架 Message：只实现 ``send``。"""

    def __init__(self, result: Any = "callback", error: BaseException | None = None) -> None:
        self.chains: list[Any] = []
        self._result = result
        self._error = error
        self.message_id = "M1"
        self.event_id = "EV1"

    async def send(self, chain: Any) -> Any:
        self.chains.append(chain)
        if self._error is not None:
            raise self._error
        return self._result


def _ctx(raw: Any = None) -> Any:
    return make_ctx(channel_id="G1", raw=raw or FakeRaw())


def _channel() -> AmiyaBotReplyChannel:
    return AmiyaBotReplyChannel(ReplyConfig(), appid="app")


async def test_voice_goes_through_chain() -> None:
    """语音必须交给框架的 Chain.voice——协议细节不留在本项目里。"""
    raw = FakeRaw()
    sent = await _channel()._send_voice(_ctx(raw), "/tmp/v.wav")

    assert sent is True
    assert len(raw.chains) == 1
    kinds = [type(item).__name__ for item in raw.chains[0].chain]
    assert "Voice" in kinds


async def test_voice_not_sent_when_framework_returns_nothing() -> None:
    """框架上传失败时不抛异常也不生成 payload，``send`` 返回 None —— 这是失败信号。"""
    raw = FakeRaw(result=None)
    sent = await _channel()._send_voice(_ctx(raw), "/tmp/v.wav")

    assert sent is False


async def test_send_raises_when_voice_not_sent() -> None:
    """``send(voice=...)`` 要把「没发出去」抛给调用方，否则回复记录会误记已发送。"""
    raw = FakeRaw(result=None)
    with pytest.raises(StellarError):
        await _channel().send(_ctx(raw), "", voice="/tmp/v.wav")


async def test_voice_exception_does_not_escape() -> None:
    """发送异常只记日志：正文这时候已经发出去了。"""
    raw = FakeRaw(error=RuntimeError("boom"))
    sent = await _channel()._send_voice(_ctx(raw), "/tmp/v.wav")

    assert sent is False


async def test_text_send_still_ignores_voice_branch() -> None:
    """不传 voice 时行为不变：只发文字，不碰语音链路。"""
    raw = FakeRaw()
    await _channel().send(_ctx(raw), "在呢", voice="")

    assert len(raw.chains) >= 1
    assert all("Voice" not in [type(i).__name__ for i in c.chain] for c in raw.chains)


class _IdRaw:
    """每次发送返回不同 message id 的框架桩。"""

    def __init__(self) -> None:
        self.count = 0
        self.message_id = "M1"
        self.event_id = "EV1"

    async def send(self, chain: Any) -> Any:
        self.count += 1
        return SimpleNamespace(response=SimpleNamespace(json={"id": f"mid-{self.count}"}))


class _RefRaw(_IdRaw):
    """带 ``ext_info.ref_idx`` 的框架桩：平台真正用来表达「引用了哪条消息」的字段。"""

    async def send(self, chain: Any) -> Any:
        body = await super().send(chain)
        body.response.json["ext_info"] = {"ref_idx": f"REFIDX_{self.count}=="}
        return body


async def test_channel_remembers_own_message_ids() -> None:
    """记录自己发出的 message_id：用户引用它时才知道「这是在点我」。"""
    from amiyabot.builtin.messageChain import Chain

    raw = _IdRaw()
    channel = _channel()
    ctx = _ctx(raw)

    await channel._send_chain(ctx, Chain(raw, at=False))
    assert channel.knows_own("mid-1")
    assert not channel.knows_own("mid-2")
    assert not channel.knows_own("")


async def test_channel_remembers_quote_index() -> None:
    """只记 message_id 是不够的：引用事件里给的是 ``ref_idx``，不是 ``ROBOT1.0_`` 消息 id。"""
    from amiyabot.builtin.messageChain import Chain

    raw = _RefRaw()
    channel = _channel()

    await channel._send_chain(_ctx(raw), Chain(raw, at=False))
    assert channel.knows_quote("REFIDX_1==")
    assert not channel.knows_quote("REFIDX_2==")


async def test_quote_is_recognised_by_text_after_restart() -> None:
    """重启后引用索引会变，只能靠「被引用的内容就是我刚说过的话」认回来。"""

    raw = _RefRaw()
    channel = _channel()
    await channel.send(_ctx(raw), "银灰精二要 4 个芯片")

    fresh = _channel()  # 模拟重启：账本清空，但同一进程里发过的文本还在
    fresh._own_texts.update(channel._own_texts)
    assert fresh.knows_quote("REFIDX_NEW==", "银灰精二要 4 个芯片")
    assert not fresh.knows_quote("REFIDX_NEW==", "这是别人说的话")


async def test_short_reply_is_not_used_as_quote_fallback() -> None:
    """太短的回复不做兜底：「好」「在呢」群友之间会互相复读，那不算点名。"""

    raw = _RefRaw()
    channel = _channel()
    await channel.send(_ctx(raw), "在呢")

    assert not channel.knows_quote("REFIDX_NEW==", "在呢")


async def test_own_message_ids_are_bounded() -> None:
    """只留最近 200 条：长期运行不能无界增长。"""
    from amiyabot.builtin.messageChain import Chain

    raw = _IdRaw()
    channel = _channel()
    ctx = _ctx(raw)

    for _ in range(205):
        await channel._send_chain(ctx, Chain(raw, at=False))

    assert len(channel._own_ids) == 200
    assert not channel.knows_own("mid-5")
    assert channel.knows_own("mid-205")
