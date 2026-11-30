"""按群配置改变输出方式：群状态探测、后续分片走主动消息、失败降级。

背景：

- ``GET /v2/groups/{openid}/bot_state`` 返回 ``allow_proactive_msg``，对应客户端
  「机器人主动在群聊内发言」开关；
- 被动消息靠 payload 的 ``msg_id`` 锚定，客户端会把它渲染成「回复 你」；
  不带锚点就是主动消息，但有额度（官方 wiki：Bot 60 qpm，单群 1 天 1000 条；
  社区实践记录称未认证场景更严），**超了直接失败、不排队**。

所以设计是「能主动就主动，任何一步不确定就退回被动」：
探测失败当不能、群没开当不能、发送失败立刻重发一次被动。
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from typing import Any

import pytest

from stellar.config import ReplyConfig
from stellar.conversation.reply import ListReplyChannel, send_chunks
from stellar.core.errors import StellarError
from stellar.integrations.qq.channel import AmiyaBotReplyChannel
from stellar.integrations.qq.state import GroupState, GroupStateCache
from tests.conftest import make_ctx

GROUP = "B1C2D3E4F5061728394A5B6C7D8E9F01"  # 合成的 group_openid


class _FakeApi:
    """最小化的 ``get_group_bot_state`` 实现（记录调用次数）。"""

    def __init__(self, payload: dict[str, Any] | None = None, error: BaseException | None = None) -> None:
        self.payload = payload or {}
        self.error = error
        self.calls = 0

    async def get_group_bot_state(self, group_openid: str) -> dict[str, Any]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.payload


# ---------------------------------------------------------------------------
# GroupStateCache
# ---------------------------------------------------------------------------


async def test_cache_parses_bot_state_fields() -> None:
    api = _FakeApi(
        {
            "member_openid": "BOT",
            "allow_proactive_msg": True,
            "recv_msg_setting": "all",
            "member_role": "member",
        }
    )
    cache = GroupStateCache()
    cache.bind(api)

    state = await cache.get(GROUP)

    assert state.ok
    assert state.allow_proactive_msg is True
    assert state.recv_msg_setting == "all"
    assert state.member_role == "member"


async def test_cache_hit_does_not_refetch() -> None:
    """TTL 内重复查询只打一次 API —— 这个接口 30 QPM，每次消息都查会被限流。"""
    api = _FakeApi({"allow_proactive_msg": True})
    cache = GroupStateCache()
    cache.bind(api)

    for _ in range(5):
        await cache.get(GROUP)

    assert api.calls == 1


async def test_expired_entry_triggers_refetch() -> None:
    api = _FakeApi({"allow_proactive_msg": True})
    cache = GroupStateCache()
    cache.bind(api)
    await cache.get(GROUP)

    # 直接把缓存时间戳拨到过去，避免 sleep 拖慢用例
    cache._items[GROUP] = (time.monotonic() - 10_000, GroupState(allow_proactive_msg=True))
    await cache.get(GROUP)

    assert api.calls == 2


async def test_probe_failure_is_cached_and_treated_as_unsupported() -> None:
    """探测失败（如 11253 无权限）按「不能主动」处理，且要缓存，避免每条消息重试。"""
    api = _FakeApi(error=RuntimeError("11253 应用无接口访问权限"))
    cache = GroupStateCache()
    cache.bind(api)

    first = await cache.get(GROUP)
    second = await cache.get(GROUP)

    assert first.ok is False
    assert first.allow_proactive_msg is False, "失败必须当不能，绝不能乐观放行"
    assert second.ok is False
    assert api.calls == 1, "失败结果也要缓存"


async def test_unbound_api_is_safe() -> None:
    """通道在 app.py 就创建、api 要等 build() 才有；未绑定时不能炸。"""
    cache = GroupStateCache()

    state = await cache.get(GROUP)

    assert state.ok is False
    assert state.allow_proactive_msg is False


async def test_empty_group_id_is_rejected_without_calling_api() -> None:
    api = _FakeApi({"allow_proactive_msg": True})
    cache = GroupStateCache()
    cache.bind(api)

    state = await cache.get("")

    assert state.ok is False
    assert api.calls == 0


class _AmitypeResponse(str):
    """复刻 ``amiyautils.httpRequestsUtils.Response``：``str`` 子类 + ``json`` property。

    这个形态曾经把探测打挂：``isinstance(raw, dict)`` 为 False、``raw.json()`` 会
    TypeError（property 已经求值成 dict 了）。单元测试里的假 api 当时直接返回 dict，
    与真实返回不一致，所以没抓到——这条用例就是补这个缺口。
    """

    def __new__(cls, text: str, payload: dict[str, Any] | None) -> _AmitypeResponse:
        # str 的子类只能用 __new__ 构造：__init__ 的第二个位置参数会被 str 当成 encoding
        obj = super().__new__(cls, text)
        obj._payload = payload
        return obj

    @property
    def json(self) -> dict[str, Any] | None:
        return self._payload


class _RawApi:
    """返回原始对象（不预先转 dict）的假 api。"""

    def __init__(self, raw: Any) -> None:
        self.raw = raw

    async def get_group_bot_state(self, group_openid: str) -> Any:
        return self.raw


async def test_parses_str_subclass_response() -> None:
    """真实接口返回的 ``Response`` 是 str 子类，必须走 ``.json`` 属性解析。"""
    payload = {"allow_proactive_msg": True, "recv_msg_setting": "all", "member_role": "member"}
    cache = GroupStateCache()
    cache.bind(_RawApi(_AmitypeResponse(json.dumps(payload), payload)))

    state = await cache.get(GROUP)

    assert state.ok, f"解析失败：{state.error}"
    assert state.allow_proactive_msg is True
    assert state.recv_msg_setting == "all"


async def test_parses_plain_json_string() -> None:
    """其它封装可能直接返回 JSON 文本；同样要能解析。"""
    cache = GroupStateCache()
    cache.bind(_RawApi(json.dumps({"allow_proactive_msg": True})))

    state = await cache.get(GROUP)

    assert state.ok
    assert state.allow_proactive_msg is True


async def test_unparsable_response_degrades_to_unsupported() -> None:
    """响应不是 JSON（如网关返回 HTML 错误页）→ 当未开通，绝不乐观放行。"""
    cache = GroupStateCache()
    cache.bind(_RawApi(_AmitypeResponse("<html>502 Bad Gateway</html>", None)))

    state = await cache.get(GROUP)

    assert state.ok is False
    assert state.error == "unexpected_response"
    assert state.allow_proactive_msg is False


# ---------------------------------------------------------------------------
# 分片：首片永远被动
# ---------------------------------------------------------------------------


async def test_first_chunk_is_never_proactive() -> None:
    """第一条是这次对话的入口，必须带锚点（被动）；只有跟句才尝试主动。"""
    channel = ListReplyChannel()
    ctx = make_ctx()

    await send_chunks(channel, ctx, ["第一段", "第二段", "第三段"], at=True, proactive_followups=True)

    assert channel.proactive_flags == [False, True, True]
    assert channel.at_flags == [True, False, False], "@ 仍然只给第一条"


async def test_proactive_disabled_keeps_everything_passive() -> None:
    channel = ListReplyChannel()

    await send_chunks(channel, make_ctx(), ["A", "B"], at=True, proactive_followups=False)

    assert channel.proactive_flags == [False, False]


async def test_single_chunk_never_needs_proactive() -> None:
    """只有一条时不存在「跟句」，不该为一个标记去消耗主动消息额度。"""
    channel = ListReplyChannel()

    await send_chunks(channel, make_ctx(), ["就一句"], at=True, proactive_followups=True)

    assert channel.proactive_flags == [False]


# ---------------------------------------------------------------------------
# 通道：能不能主动、失败怎么退化
# ---------------------------------------------------------------------------


def _channel(api: Any = None) -> AmiyaBotReplyChannel:
    ch = AmiyaBotReplyChannel(ReplyConfig(proactive_followups=True), "1906367585")
    if api is not None:
        ch.bind_api(api)
    return ch


async def test_can_proactive_requires_group_and_open_flag() -> None:
    ch = _channel(_FakeApi({"allow_proactive_msg": True}))

    group_ctx = make_ctx()
    direct_ctx = make_ctx(channel="direct")

    assert await ch._can_proactive(group_ctx) is True
    assert await ch._can_proactive(direct_ctx) is False, "私聊没有回复标记，不需要主动消息"


async def test_can_proactive_false_when_group_disallows() -> None:
    ch = _channel(_FakeApi({"allow_proactive_msg": False}))

    assert await ch._can_proactive(make_ctx()) is False


async def test_can_proactive_false_when_config_disabled() -> None:
    """配置关掉时连探测都不该发生（省一次 API 调用）。"""
    api = _FakeApi({"allow_proactive_msg": True})
    ch = AmiyaBotReplyChannel(ReplyConfig(proactive_followups=False), "1906367585")
    ch.bind_api(api)

    assert await ch._can_proactive(make_ctx()) is False
    assert api.calls == 0


async def test_proactive_failure_falls_back_to_passive(monkeypatch: pytest.MonkeyPatch) -> None:
    """主动消息失败（额度耗尽等）必须立刻用原 data 重发一次被动，不能让话消失。"""
    ch = _channel(_FakeApi({"allow_proactive_msg": True}))
    sent: list[Any] = []

    async def fake_send_chain(ctx: Any, chain: Any) -> None:
        sent.append(chain)
        if len(sent) == 1:
            raise StellarError("40034102 主动消息失败")

    monkeypatch.setattr(ch, "_send_chain", fake_send_chain)

    ctx = make_ctx()
    ctx.raw = SimpleNamespace(message_id="MSG_1", event_id="")

    await ch._send_proactive(ctx, "跟句", (), False)

    assert len(sent) == 2, "第一次主动失败后必须再发一次被动"
    assert ctx.raw.message_id == "MSG_1", "不能污染原对象（后续还要靠它回复）"


async def test_proactive_strips_anchor(monkeypatch: pytest.MonkeyPatch) -> None:
    """主动消息的判定标准就是 payload 不带锚点，两个锚点字段都要清。"""
    ch = _channel(_FakeApi({"allow_proactive_msg": True}))
    seen: list[Any] = []

    async def fake_send_chain(ctx: Any, chain: Any) -> None:
        seen.append(chain.data)

    monkeypatch.setattr(ch, "_send_chain", fake_send_chain)

    ctx = make_ctx()
    ctx.raw = SimpleNamespace(message_id="MSG_1", event_id="EVENT_1")

    await ch._send_proactive(ctx, "跟句", (), False)

    assert len(seen) == 1
    assert seen[0].message_id is None, "留着 msg_id 就还是被动消息"
    assert seen[0].event_id is None, "event_id 优先级更高，同样要清"
