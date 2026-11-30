"""会话记忆测试：三套会话键 + 裁剪 + TTL 清理 + LRU 上限。

时钟全部由 ``FakeClock`` 注入，用例不 ``sleep``。
"""

from __future__ import annotations

from typing import Any

import pytest

from stellar.config import MemoryConfig
from stellar.conversation.memory import TRUNCATE_MARKER, SessionMemory, build_session_key
from stellar.core.contracts import ChatMessage
from tests.conftest import FakeClock, make_ctx


def _factory(
    clock: FakeClock,
    *,
    max_turns: int = 10,
    idle_ttl_s: float = 1800.0,
    max_sessions: int = 200,
    max_chars_per_message: int = 2000,
) -> SessionMemory:
    return SessionMemory(
        MemoryConfig(
            max_turns=max_turns,
            idle_ttl_s=idle_ttl_s,
            max_sessions=max_sessions,
            max_chars_per_message=max_chars_per_message,
        ),
        clock=clock,
    )


# ---------------------------------------------------------------------------
# 会话键
# ---------------------------------------------------------------------------


def test_session_key_for_direct_message() -> None:
    """私聊：``direct:{user_id}``（用 user_id 而非 user_openid）。"""
    ctx = make_ctx(channel="direct", user_id="8F3A", channel_id="", guild_id="")
    assert build_session_key(ctx) == "direct:8F3A"


def test_session_key_for_guild_channel() -> None:
    """QQ 频道：``channel:{guild_id}:{channel_id}:{user_id}``。"""
    ctx = make_ctx(channel="channel", user_id="789", channel_id="456", guild_id="123")
    assert build_session_key(ctx) == "channel:123:456:789"


def test_session_key_for_group() -> None:
    """QQ 群：``group:{channel_id}:{user_id}``（channel_id 即 group_id）。"""
    ctx = make_ctx(channel="group", user_id="8F3A", channel_id="98765", guild_id="")
    assert build_session_key(ctx) == "group:98765:8F3A"


def test_session_key_fallback_when_ids_missing() -> None:
    """channel_id 与 guild_id 皆空 → ``unknown:{user_id}``（仅日志告警用）。"""
    ctx = make_ctx(channel="group", user_id="U9", channel_id="", guild_id="")
    assert build_session_key(ctx) == "unknown:U9"


def test_session_key_differs_between_scopes() -> None:
    """同一用户在群 / 频道 / 私聊下互不串记忆。"""
    user = "U1"
    keys = {
        build_session_key(make_ctx(user_id=user, channel="group", channel_id="G1")),
        build_session_key(make_ctx(user_id=user, channel="channel", channel_id="C1", guild_id="GD1")),
        build_session_key(make_ctx(user_id=user, channel="direct", channel_id="", guild_id="")),
    }
    assert len(keys) == 3


# ---------------------------------------------------------------------------
# 读写与裁剪
# ---------------------------------------------------------------------------


def test_snapshot_of_unknown_key_is_empty() -> None:
    """没有历史的会话返回空列表（不抛异常）。"""
    memory = _factory(FakeClock())
    assert memory.snapshot("group:404:u") == []
    assert memory.size() == 0


def test_append_then_snapshot_returns_user_and_assistant() -> None:
    """一轮问答落库后，快照首条是 user、次条是 assistant。"""
    memory = _factory(FakeClock())

    memory.append("group:1:u", "银灰精二需要什么材料", "需要近卫双芯片 ×4")

    messages = memory.snapshot("group:1:u")
    assert [message.role for message in messages] == ["user", "assistant"]
    assert messages[0].content == "银灰精二需要什么材料"
    assert messages[1].content == "需要近卫双芯片 ×4"


def test_max_turns_trimming_keeps_latest_turns() -> None:
    """``max_turns=2`` → 只保留最近 2 轮（4 条消息），且从第 2 轮开始。"""
    memory = _factory(FakeClock(), max_turns=2)

    for index in range(1, 4):
        memory.append("k", f"q{index}", f"a{index}")

    messages = memory.snapshot("k")
    assert len(messages) == 4
    assert [message.content for message in messages] == ["q2", "a2", "q3", "a3"]
    assert messages[0].role == "user"


def test_first_message_is_always_user() -> None:
    """首条必须是 user：即使内部残留以 assistant 开头的记录也要对齐到轮首。"""
    memory = _factory(FakeClock(), max_turns=3)
    memory.append("k", "q1", "a1")

    # 白盒注入「以 assistant 开头」的历史（模拟旧版本数据 / 裁剪残留）
    record = memory._sessions["k"]  # 本用例专门验证对齐逻辑
    record.turns.appendleft(ChatMessage(role="assistant", content="孤立回答"))

    messages = memory.snapshot("k")
    assert messages, "至少应保留一条消息"
    assert messages[0].role == "user"
    assert [message.content for message in messages] == ["q1", "a1"]


def test_long_message_is_trimmed_with_marker() -> None:
    """单条超长消息按 60%/40% 瘦身，并带省略标记。"""
    memory = _factory(FakeClock(), max_chars_per_message=10)
    long_answer = "银" * 500

    memory.append("k", "q", long_answer)

    answer = memory.snapshot("k")[1]
    assert TRUNCATE_MARKER in answer.content
    assert len(answer.content) <= 10 + len(TRUNCATE_MARKER)
    assert answer.content.startswith("银")


def test_snapshot_does_not_leak_tool_messages() -> None:
    """记忆只存 user/assistant，tool 回填消息不入库。"""
    memory = _factory(FakeClock())
    memory.append("k", "q", "a")

    roles = {message.role for message in memory.snapshot("k")}
    assert roles == {"user", "assistant"}


def test_append_with_empty_key_is_ignored() -> None:
    """空会话键（未识别的消息）不入库，避免垃圾会话堆积。"""
    memory = _factory(FakeClock())

    memory.append("", "q", "a")

    assert memory.size() == 0


def test_sessions_are_isolated_by_key() -> None:
    """不同会话键互不可见。"""
    memory = _factory(FakeClock())

    memory.append("group:1:u1", "q1", "a1")
    memory.append("group:2:u2", "q2", "a2")

    assert len(memory.snapshot("group:1:u1")) == 2
    assert memory.snapshot("group:1:u1")[0].content == "q1"
    assert memory.snapshot("group:2:u2")[0].content == "q2"
    assert memory.size() == 2


# ---------------------------------------------------------------------------
# TTL 与 LRU
# ---------------------------------------------------------------------------


def test_idle_session_is_pruned_after_ttl() -> None:
    """空闲超过 ``idle_ttl_s`` 的会话被 ``prune()`` 清理并返回数量。"""
    clock = FakeClock()
    memory = _factory(clock, idle_ttl_s=100.0)
    memory.append("k", "q", "a")

    clock.advance(99.0)
    assert memory.prune() == 0, "未超时不应被清理"

    clock.advance(2.0)
    assert memory.prune() == 1
    assert memory.snapshot("k") == []


def test_snapshot_triggers_prune_of_idle_sessions() -> None:
    """``snapshot`` 顺带清理空闲会话（不依赖后台任务）。"""
    clock = FakeClock()
    memory = _factory(clock, idle_ttl_s=10.0)
    memory.append("k1", "q", "a")
    memory.append("k2", "q", "a")

    clock.advance(11.0)
    memory.snapshot("k2")

    assert memory.size() == 0


def test_lru_eviction_when_max_sessions_exceeded() -> None:
    """会话数超过 ``max_sessions`` → 淘汰最久未活跃者。"""
    clock = FakeClock()
    memory = _factory(clock, max_sessions=2)

    memory.append("a", "q", "a")
    clock.advance(1.0)
    memory.append("b", "q", "a")
    clock.advance(1.0)
    memory.append("c", "q", "a")

    assert memory.size() == 2
    assert "a" not in memory.keys(), "最久未活跃的会话应被淘汰"
    assert set(memory.keys()) == {"b", "c"}


def test_recent_activity_protects_session_from_lru() -> None:
    """再次活跃会刷新 ``last_active``，从而不会被优先淘汰。"""
    clock = FakeClock()
    memory = _factory(clock, max_sessions=2)

    memory.append("a", "q1", "a1")
    clock.advance(1.0)
    memory.append("b", "q1", "a1")
    clock.advance(1.0)
    memory.append("a", "q2", "a2")  # a 变成最新
    clock.advance(1.0)
    memory.append("c", "q1", "a1")

    assert set(memory.keys()) == {"a", "c"}
    assert "b" not in memory.keys()


# ---------------------------------------------------------------------------
# reset
# ---------------------------------------------------------------------------


def test_reset_returns_true_when_session_exists() -> None:
    """``/reset`` 的底层：存在则删除并返回 True。"""
    memory = _factory(FakeClock())
    memory.append("k", "q", "a")

    assert memory.reset("k") is True
    assert memory.snapshot("k") == []
    assert memory.size() == 0


def test_reset_returns_false_when_session_missing() -> None:
    """不存在的会话 reset 返回 False（命令仍然要给人回话）。"""
    memory = _factory(FakeClock())
    assert memory.reset("nope") is False


@pytest.mark.parametrize("max_turns", [1, 3])
def test_snapshot_length_never_exceeds_two_turns(max_turns: int) -> None:
    """快照长度上限恒为 ``2 * max_turns``。"""
    memory = _factory(FakeClock(), max_turns=max_turns)
    for index in range(max_turns + 5):
        memory.append("k", f"q{index}", f"a{index}")

    messages: list[Any] = memory.snapshot("k")
    assert len(messages) <= 2 * max_turns
