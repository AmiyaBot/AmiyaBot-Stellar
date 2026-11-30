"""过滤其它机器人的消息。

群里常有播报/转发类机器人。不过滤有三重代价：污染旁听上下文、触发「叫名字」，
以及最危险的——**两个机器人互相 @ 形成无限循环**，每一轮都是真实 LLM 调用。

平台给了判断依据：官方事件体 ``author`` 里有 ``bot`` 布尔字段，框架 2.1.9 起解包为
``Message.is_bot``，所以直接读即可，不用维护机器人 openid 黑名单。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from stellar.config import AmbientConfig, BotConfig
from stellar.conversation.at import (
    downgrade_at_other_bot,
    has_unmatched_at_mark,
    mentions_id,
    mentions_other_bot,
)
from stellar.conversation.trigger import (
    TRIGGER_AMBIENT,
    TRIGGER_IGNORE,
    TRIGGER_MENTION,
    classify,
    is_bot_author,
)

# 群里另一个机器人的 openid（合成值，形状与 member_openid 一致）
OTHER_BOT = "A1B2C3D4E5F60718293A4B5C6D7E8F90"
# 本机器人自己的 openid
SELF_BOT = "0F1E2D3C4B5A69788796A5B4C3D2E1F0"


def _msg(text: str, **overrides: Any) -> Any:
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


def _bot_message(text: str, **overrides: Any) -> Any:
    """构造一条「另一个机器人发的」消息（``author.bot`` 已由框架解包成 ``is_bot``）。"""
    return _msg(text, is_bot=True, **overrides)


# ---------------------------------------------------------------------------
# is_bot_author
# ---------------------------------------------------------------------------


def test_reads_bot_flag() -> None:
    assert is_bot_author(_bot_message("播报")) is True
    assert is_bot_author(_msg("聊天", is_bot=False)) is False


def test_missing_flag_defaults_to_human() -> None:
    """字段缺失时一律当人处理——不能因为拿不到标记就把正常用户挡掉。"""
    assert is_bot_author(_msg("聊天")) is False
    assert is_bot_author(SimpleNamespace(text="没有 is_bot 属性")) is False


# ---------------------------------------------------------------------------
# classify
# ---------------------------------------------------------------------------


def test_bot_message_is_ignored() -> None:
    trigger = classify(_bot_message("【定时播报】今天的关卡已刷新"), BotConfig(), AmbientConfig())

    assert trigger == TRIGGER_IGNORE


def test_bot_message_is_ignored_even_when_it_mentions_us() -> None:
    """连 @ 都不回：机器人互相 @ 会无限循环，每轮都是真实 LLM 调用。"""
    trigger = classify(_bot_message("阿米娅在吗", is_at=True), BotConfig(), AmbientConfig())

    assert trigger == TRIGGER_IGNORE


def test_bot_message_with_name_in_text_is_also_ignored() -> None:
    """「叫名字」这条通路也不能被其它机器人触发。"""
    trigger = classify(_bot_message("阿米娅……"), BotConfig(), AmbientConfig())

    assert trigger == TRIGGER_IGNORE


def test_bot_message_passes_when_filter_disabled() -> None:
    """确实需要「别的机器人来调你」时才关 ignore_bots。"""
    trigger = classify(
        _bot_message("播报"),
        BotConfig(ignore_bots=False),
        AmbientConfig(),
    )

    assert trigger == TRIGGER_AMBIENT


def test_human_message_is_unaffected() -> None:
    trigger = classify(_msg("银灰精二需要什么材料"), BotConfig(), AmbientConfig())

    assert trigger == TRIGGER_AMBIENT


# ---------------------------------------------------------------------------
# @ 的是别的机器人
#
# amiyabot 的 remove_at_mark 把 mentions 里任意一个 bot 条目当成「自己」，
# 群里有第二个机器人时这个假设必然误判，所以要用 bot_openid 精确复核。
# ---------------------------------------------------------------------------


def _at_bot_message(target_id: str, text: str = "佩丽卡", **overrides: Any) -> Any:
    """构造一条「@ 了某个机器人」的消息（is_at 是框架误判后的结果）。"""
    return _msg(
        text,
        is_at=True,
        message={
            "author": {"bot": False, "username": "甲"},
            "content": f"<@{target_id}> {text}",
            "mentions": [{"id": target_id, "bot": True, "username": "另一个机器人"}],
        },
        **overrides,
    )


def test_mentions_other_bot_detects_bot_entry() -> None:
    assert mentions_other_bot(_at_bot_message(OTHER_BOT)) is True


def test_mentions_other_bot_is_false_for_humans() -> None:
    data = _msg(
        "在吗",
        message={"content": "<@HUMAN1> 在吗", "mentions": [{"id": "HUMAN1", "bot": False}]},
    )

    assert mentions_other_bot(data) is False


def test_mentions_id_reads_both_content_and_mentions() -> None:
    data = _at_bot_message(OTHER_BOT)

    assert mentions_id(data, OTHER_BOT) is True
    assert mentions_id(data, SELF_BOT) is False
    assert mentions_id(data, "") is False


def test_at_other_bot_is_downgraded_to_ambient() -> None:
    """核心用例：@ 的是别的机器人 → 不当成被点名，退成旁听。

    事故现场就是这条：classify 因为框架的误判返回了 mention，
    必须在这里被拦下来，否则它会去回答本该另一个机器人回答的问题。
    """
    data = _at_bot_message(OTHER_BOT)
    trigger = classify(data, BotConfig(), AmbientConfig())
    assert trigger == TRIGGER_MENTION, "前提：框架的误判确实产生了 mention"

    assert downgrade_at_other_bot(trigger, data, SELF_BOT) == TRIGGER_AMBIENT


def test_at_self_is_not_downgraded() -> None:
    """@ 的确实是自己（mentions 里带的就是自己的 openid）→ 保持 mention。"""
    data = _at_bot_message(SELF_BOT)
    trigger = classify(data, BotConfig(), AmbientConfig())

    assert downgrade_at_other_bot(trigger, data, SELF_BOT) == TRIGGER_MENTION


def test_unknown_own_openid_keeps_mention() -> None:
    """拿不到自己的 openid（探测失败）时保持原判。

    取舍：宁可偶尔多答一句，也不要因为一次探测失败就把真的 @ 降级成旁听——
    用户 @ 了却被无视，比机器人多说一句更难解释。
    """
    data = _at_bot_message(OTHER_BOT)
    trigger = classify(data, BotConfig(), AmbientConfig())

    assert downgrade_at_other_bot(trigger, data, "") == TRIGGER_MENTION


def test_message_without_bot_mentions_is_untouched() -> None:
    """没 @ 任何机器人的普通消息不受影响。"""
    data = _msg("银灰精二需要什么材料")
    trigger = classify(data, BotConfig(), AmbientConfig())

    assert downgrade_at_other_bot(trigger, data, SELF_BOT) == trigger


def test_direct_message_is_never_downgraded() -> None:
    """私聊没有 @ 的概念，不能被这条规则碰到。"""
    data = _msg("在吗", is_direct=True, message={"mentions": [{"id": OTHER_BOT, "bot": True}]})
    trigger = classify(data, BotConfig(), AmbientConfig())
    assert trigger != TRIGGER_MENTION

    assert downgrade_at_other_bot(trigger, data, SELF_BOT) == trigger


# ---------------------------------------------------------------------------
# 第二条误判路径：mentions 里没有 bot，但有残留 <@xxx>
#
# remove_at_mark 的另一个分支：
#     elif AT_MARK_PATTERN.search(text):
#         data.is_at = True          # 任何残留标记都当成 @ 机器人
# 比第一条更宽：@ 一个不在 mentions 里的人也会命中。
# ---------------------------------------------------------------------------


def _at_unlisted_message(target_id: str = "SOMEONE_ELSE") -> Any:
    """mentions 为空（或没有该对象），content 里却有它的 @ 标记。"""
    return _msg(
        "佩丽卡",
        is_at=True,
        message={
            "author": {"bot": False, "username": "甲"},
            "content": f"<@{target_id}> 佩丽卡",
            "mentions": [],
        },
    )


def test_has_unmatched_at_mark_detects_extra_marks() -> None:
    assert has_unmatched_at_mark(_at_unlisted_message()) is True


def test_has_unmatched_at_mark_is_false_when_counts_match() -> None:
    data = _msg(
        "在吗",
        message={
            "content": "<@HUMAN1> 在吗",
            "mentions": [{"id": "HUMAN1", "bot": False}],
        },
    )

    assert has_unmatched_at_mark(data) is False


def test_at_unlisted_target_is_downgraded() -> None:
    """@ 了一个不在 mentions 里的对象 → 也可能是 @ 别人，不当成被点名。"""
    data = _at_unlisted_message()
    trigger = classify(data, BotConfig(), AmbientConfig())
    assert trigger == TRIGGER_MENTION

    assert downgrade_at_other_bot(trigger, data, SELF_BOT) == TRIGGER_AMBIENT


def test_at_self_via_content_mark_is_kept() -> None:
    """标记就是自己的 openid（即使 mentions 里没有自己）→ 保持 mention。

    平台在某些事件形态下不把机器人放进 mentions，只留标记；这时必须认出来，
    否则用户 @ 了却被无视。
    """
    data = _at_unlisted_message(SELF_BOT)
    trigger = classify(data, BotConfig(), AmbientConfig())

    assert downgrade_at_other_bot(trigger, data, SELF_BOT) == TRIGGER_MENTION


def test_mention_without_any_mark_is_kept() -> None:
    """没有任何 @ 标记时，is_at 来自事件类型（平台认定 @ 了机器人），不能降级。"""
    data = _msg("佩丽卡", is_at=True, message={"author": {"bot": False}, "content": "佩丽卡", "mentions": []})
    trigger = classify(data, BotConfig(), AmbientConfig())
    assert trigger == TRIGGER_MENTION

    assert downgrade_at_other_bot(trigger, data, SELF_BOT) == TRIGGER_MENTION
