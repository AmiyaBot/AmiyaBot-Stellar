"""@ 归属判定：这条消息 @ 的到底是谁。

为什么单独成模块：``amiyabot`` 的 ``remove_at_mark`` 有两条把「@ 别人」当成「@ 我」的
路径，修法是在四态判定之外再按 id 复核一次。这套规则与「该走哪条链路」正交，
放在 ``trigger.py`` 里会互相干扰，也让那个文件难以一眼读完。

本模块只读原始 payload（鸭子类型），不依赖框架。
"""

from __future__ import annotations

import re
from typing import Any

from stellar.conversation.trigger import TRIGGER_AMBIENT, TRIGGER_MENTION, Trigger

# content 里的 @ 标记：<@openid> / <@!openid>（与框架 package.py 的形态一致）
_AT_MARK_RE = re.compile(r"<@!?[^>\s]+>")


def mentions_other_bot(data: Any) -> bool:
    """这条消息的 ``mentions`` 里有没有机器人条目。

    为什么需要单独判断：``amiyabot`` 的 ``remove_at_mark`` 里有一段

    .. code-block:: python

        if user.get('bot'):
            bot_id = uid          # 把任意一个 bot 当成「自己」

    群里有第二个机器人时这个假设不成立：``@别的机器人`` 会被判成 ``@我``，
    然后它就跑出来回答本该由别人回答的问题（见 ``docs/BEHAVIOR.md`` §4）。
    """
    payload = getattr(data, "message", None)
    if not isinstance(payload, dict):
        return False
    for user in payload.get("mentions") or []:
        if isinstance(user, dict) and user.get("bot"):
            return True
    return False


def mentions_id(data: Any, target: str) -> bool:
    """原始 content / mentions 里有没有 @ 到这个 id。"""
    if not target:
        return False
    payload = getattr(data, "message", None)
    if not isinstance(payload, dict):
        return False

    for user in payload.get("mentions") or []:
        if isinstance(user, dict) and str(user.get("id") or "") == target:
            return True

    content = str(payload.get("content") or "")
    return f"<@{target}>" in content or f"<@!{target}>" in content


def has_at_mark(data: Any) -> bool:
    """这条消息的原始 content / mentions 里有没有 @ 任何人。

    ``amiyabot`` 对「没有 bot 条目但有残留 ``<@xxx>``」的消息也会置 ``is_at``
    （``remove_at_mark`` 的 ``elif AT_MARK_PATTERN.search(text)`` 分支），
    也就是把「@ 了一个不在 mentions 里的对象」当成「@ 机器人」。
    """
    payload = getattr(data, "message", None)
    if not isinstance(payload, dict):
        return False
    if payload.get("mentions"):
        return True
    return bool(_AT_MARK_RE.search(str(payload.get("content") or "")))


def has_unmatched_at_mark(data: Any) -> bool:
    """content 里的 @ 标记比 ``mentions`` 多 → 有 @ 对象不在 mentions 里。

    这种消息最可疑：框架会把它当成「@ 机器人」（``remove_at_mark`` 的通配分支），
    但真正被 @ 的可能是另一个机器人或不在 mentions 里的用户。
    """
    payload = getattr(data, "message", None)
    if not isinstance(payload, dict):
        return False
    marks = _AT_MARK_RE.findall(str(payload.get("content") or ""))
    mentions = [item for item in (payload.get("mentions") or []) if isinstance(item, dict)]
    return len(marks) > len(mentions)


def downgrade_at_other_bot(trigger: Trigger, data: Any, bot_openid: str) -> Trigger:
    """如果这条消息 @ 的**不是自己**，把 ``mention`` 降级成 ``ambient``。

    为什么必须在 ``classify`` 之外补一层：``amiyabot`` 的 ``remove_at_mark`` 有两条
    误判路径，两条都把「@ 了别人」当成「@ 我」：

    1. ``mentions`` 里有任意 ``bot: true`` 的条目 → 直接拿它当机器人自己。
       群里有第二个机器人时必然触发。
    2. 没有 bot 条目、但 content 里残留 ``<@xxx>`` → 一律当成 @ 机器人。

    所以判据不能是「有没有 @ 机器人」，而是「@ 的 id 里有没有**我**」：
    只要 ``bot_openid`` 已知且所有标记都不是它，就说明这条消息不是给我们的。

    ``bot_openid`` 为空（探测失败 / 非群聊）时**保持原判**：宁可偶尔多答一句，
    也不要因为拿不到 openid 就把真的 @ 降级成旁听。
    """
    if trigger != TRIGGER_MENTION or not bot_openid:
        return trigger
    if mentions_id(data, bot_openid):
        return trigger
    # 没有任何 @ 标记：说明 is_at 来自事件类型（平台认定 @ 了机器人），保持原判
    if not has_at_mark(data):
        return trigger
    return TRIGGER_AMBIENT


__all__ = [
    "downgrade_at_other_bot",
    "has_at_mark",
    "has_unmatched_at_mark",
    "mentions_id",
    "mentions_other_bot",
]
