"""群聊里「叫名字」而不 @ 的判定（隐性 @）。

真实场景：用户在群里喊「兔兔在吗」「阿米娅……」，并不点 @。这类消息应该被当成
在跟机器人说话，走完整 Agent——而不是丢进旁听缓冲等 8 秒静默再赌一次插话。

难点在**误判**：``阿米娅`` 在明日方舟群里首先是角色名。「阿米娅这个干员强吗」是在聊角色，
机器人跳出来回答比不回答难看得多。所以判定必须严格，宁可漏判。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from stellar.config import AmbientConfig, BotConfig
from stellar.conversation.trigger import (
    TRIGGER_AMBIENT,
    TRIGGER_IGNORE,
    TRIGGER_MENTION,
    classify,
    looks_like_summon,
)

NAMES = ["阿米娅", "amiya", "兔兔"]


def _msg(text: str, **overrides: Any) -> Any:
    """构造一条鸭子类型的群消息（``classify`` 全部用 getattr 读）。"""
    payload: dict[str, Any] = {
        "text": text,
        "is_at": False,
        "is_direct": False,
        "is_self": False,
        "guild_id": "",
        "image": None,
        "user_id": "u1",
        "nickname": "甲",
        "channel_id": "G1",
        "message_id": "M1",
        "at_target": [],
        "reference_message_id": "",
    }
    payload.update(overrides)
    return SimpleNamespace(**payload)


# ---------------------------------------------------------------------------
# 判据：这些是在叫它
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "兔兔在吗",
        "兔兔在不在",
        "阿米娅……",
        "阿米娅",
        "兔兔",
        "阿米娅？",
        "阿米娅！！",
        "阿米娅你好",
        "amiya 在吗",
        "AmIya?",  # 大小写不敏感
        "兔兔帮我查查银灰",
        "阿米娅 在吗？",
        "在吗兔兔",  # 名字在后面，但除名字外只剩呼叫词
        "阿米娅，H12-4 掉什么",  # 呼语逗号 ＝ 在喊人（对比：没有逗号就是定语）
        "阿米娅, 这个干员强吗",  # 有逗号停顿，也是在对她说
        "兔兔 你看看这个",  # 空格停顿 + 请求动词
    ],
)
def test_summon_phrases_are_recognised(text: str) -> None:
    assert looks_like_summon(text, NAMES) is True


# ---------------------------------------------------------------------------
# 判据：这些不是在叫它（误判防线）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "阿米娅这个干员强吗",  # 在聊角色：名字之外还有实义内容
        "阿米娅强吗",  # 「强吗」不是呼叫词
        "阿米娅在岛上",  # 「在」单独不算呼叫词，否则这句会被误判
        "兔兔这个人不错",
        "银灰精二需要什么材料",  # 压根没提名字
        "阿米娅和凯尔希的关系是什么样的",
        "",
        "   ",
    ],
)
def test_non_summon_phrases_are_rejected(text: str) -> None:
    assert looks_like_summon(text, NAMES) is False


def test_empty_name_list_never_matches() -> None:
    assert looks_like_summon("兔兔在吗", []) is False


# ---------------------------------------------------------------------------
# classify：判定命中就升级成 mention
# ---------------------------------------------------------------------------


def test_summon_upgrades_to_mention() -> None:
    """没 @ 但叫了名字 → 走完整 Agent（有记忆、有上下文），不是旁听。"""
    trigger = classify(_msg("兔兔在吗"), BotConfig(), AmbientConfig(enabled=True))

    assert trigger == TRIGGER_MENTION


def test_plain_chat_still_goes_to_ambient() -> None:
    trigger = classify(_msg("银灰精二需要什么材料"), BotConfig(), AmbientConfig(enabled=True))

    assert trigger == TRIGGER_AMBIENT


def test_role_talk_is_not_treated_as_mention() -> None:
    """群里聊「阿米娅」这个角色，不能被当成在叫机器人。"""
    trigger = classify(_msg("阿米娅这个干员强吗"), BotConfig(), AmbientConfig(enabled=True))

    assert trigger == TRIGGER_AMBIENT


def test_summon_respects_prefix() -> None:
    """配了统一前缀时，叫名字也得带前缀——没带就是没按约定开口。"""
    trigger = classify(_msg("兔兔在吗"), BotConfig(prefix="/"), AmbientConfig())

    assert trigger == TRIGGER_IGNORE


def test_summon_with_prefix_is_mention() -> None:
    trigger = classify(_msg("/兔兔在吗"), BotConfig(prefix="/"), AmbientConfig())

    assert trigger == TRIGGER_MENTION


def test_summon_works_even_when_ambient_disabled() -> None:
    """旁听关掉不影响「叫名字」：这是被点名，不是旁听。

    这条锁的是一个设计决策——``names`` 虽然挂在 ``ambient`` 段，
    但它的语义是「什么叫在叫我」，不该被 ``ambient.enabled`` 关掉。
    """
    trigger = classify(_msg("阿米娅……"), BotConfig(), AmbientConfig(enabled=False))

    assert trigger == TRIGGER_MENTION


def test_summon_does_not_apply_to_channel_messages() -> None:
    """频道（guild）暂不支持，别把频道消息误升级成 mention。"""
    trigger = classify(_msg("兔兔在吗", guild_id="GUILD_1"), BotConfig(), AmbientConfig())

    assert trigger == TRIGGER_IGNORE


def test_summon_does_not_apply_to_direct_messages() -> None:
    """私聊本来就不需要 @，走 direct，不该被 summon 逻辑改道。"""
    trigger = classify(_msg("兔兔在吗", is_direct=True), BotConfig(), AmbientConfig())

    assert trigger == "direct"


def test_at_message_still_wins_over_summon() -> None:
    """@ 了的消息按原规则走，不受 summon 判定影响。"""
    trigger = classify(_msg("阿米娅这个干员强吗", is_at=True), BotConfig(), AmbientConfig())

    assert trigger == TRIGGER_MENTION


# ---------------------------------------------------------------------------
# 端到端：叫名字真的走完 Agent（不只是 classify 返回一个枚举）
# ---------------------------------------------------------------------------


async def test_summon_message_gets_a_real_answer(
    make_agent: Any,
    make_pipeline: Any,
    channel: Any,
) -> None:
    """「兔兔在吗」要一路走到 Agent 并回出来，而不是停在触发判定。"""
    from stellar.conversation.trigger import build_context
    from stellar.core.contracts import ToolResult
    from tests.conftest import FakeLLMClient, FakeToolSession, make_tool, text_response

    session = FakeToolSession(
        "fake",
        [make_tool("fake", "search")],
        {"search": ToolResult(text="{}")},
    )
    agent = make_agent(FakeLLMClient([text_response("在的，博士。")]), [session])
    pipeline = make_pipeline(agent)

    trigger = classify(_msg("兔兔在吗"), BotConfig(), AmbientConfig())
    ctx = build_context(_msg("兔兔在吗"), BotConfig(), trigger)
    assert ctx is not None, "叫名字的消息不能被 build_context 丢掉"

    await pipeline.handle(ctx)

    assert channel.sent == ["在的，博士。"]
    assert ctx.session_key == "group:G1:u1", "与 @ 共用同一会话，上下文才接得上"
