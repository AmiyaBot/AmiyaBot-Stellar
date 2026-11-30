"""按钮回调（``INTERACTION_CREATE``）的纯数据解析。

QQ 把「点了消息里的按钮」当作**互动事件**推送，而不是一条消息，因此有三个后果：

1. 必须在几秒内 ``PUT /interactions/{id}`` 回应，否则用户客户端一直转圈；
2. 之后的回复没有原消息的 ``msg_id``，只能锚在这条事件的 ``id`` 上（被动消息）；
3. 事件里没有昵称、没有 message_id，会话键只能用 ``group_id + 群成员 openid`` 拼——
   与普通消息路径保持同一套规则，点了按钮才能接上刚才那段对话。

本模块只做「事件 dict → 可处理的点击」这一件事，不 import 框架，可离线测试。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from stellar.core.contracts import ChannelKind

# 互动类型（外层 type / data.type 同义）：11 = 消息按钮（内联键盘）
INTERACTION_BUTTON = 11
# 聊天场景：0 频道 / 1 群聊 / 2 单聊
CHAT_TYPE_GUILD = 0
CHAT_TYPE_GROUP = 1
CHAT_TYPE_C2C = 2

# 按钮回传文本的上限：正常是用户说出来的一句话，超长说明数据不对，截断防脏输入
MAX_CLICK_TEXT = 200

# 按钮过期后回给点击者的那句话。**不跑 Agent**：会话可能早就翻页了，
# 拿一句脱离上下文的「看城市骑兵」去查只会答非所问；但也不能沉默——
# 点了没反应，用户会以为机器人坏了。
BUTTON_EXPIRED_REPLY = "这个选项已经过期啦，博士再说一次就好。"


@dataclass(frozen=True)
class InteractionClick:
    """一次按钮点击（已归一化成与平台无关的形状）。"""

    event_id: str
    """互动事件 id：既用于 ``PUT /interactions/{id}`` 回应，也用作被动消息的锚点。"""
    text: str
    """按钮的 ``action.data``：当作「用户说了这句话」直接交给 Agent。"""
    channel: ChannelKind
    channel_id: str
    """群聊是 group_id（缺失时回落 group_openid），与普通消息一致；私聊为空。"""
    user_id: str
    """发起点击的用户（群成员 openid / 用户 openid），用于会话键。"""
    target_openid: str
    """发消息用的 openid：群聊为 group_openid，私聊为 user_openid。"""
    chat_type: int


def _as_int(value: Any) -> int:
    """把可能为字符串的数字转 int，失败按 0 处理（平台字段偶尔给字符串）。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def parse_interaction(data: Any) -> InteractionClick | None:
    """把 ``INTERACTION_CREATE`` 的事件体解析成 :class:`InteractionClick`。

    只处理 ``type=11``（消息按钮）且场景为群聊/单聊的事件；
    频道（``chat_type=0``）与其它互动类型（反馈、清空会话、授权等）返回 ``None``，
    由调用方忽略——那些要么不需要回应，要么走的是另一套接口。
    """
    if not isinstance(data, dict):
        return None

    payload = data.get("data")
    payload = payload if isinstance(payload, dict) else {}

    # 外层 type 与 data.type 含义相同，正常应当一致；只要有一个不是 11 就当成别的互动
    outer_type = data.get("type")
    inner_type = payload.get("type")
    if outer_type is None and inner_type is None:
        return None
    for value in (outer_type, inner_type):
        if value is not None and _as_int(value) != INTERACTION_BUTTON:
            return None

    resolved = payload.get("resolved")
    resolved = resolved if isinstance(resolved, dict) else {}
    text = str(resolved.get("button_data") or resolved.get("button_id") or "").strip()
    if not text:
        return None

    event_id = str(data.get("id") or "").strip()
    if not event_id:
        return None

    chat_type = _as_int(data.get("chat_type"))
    if chat_type == 0:
        # 老事件可能只给 scene：group=群聊 / c2c=单聊 / guild=频道
        chat_type = {"group": CHAT_TYPE_GROUP, "c2c": CHAT_TYPE_C2C}.get(str(data.get("scene") or ""), 0)

    group_openid = str(data.get("group_openid") or "")
    user_openid = str(data.get("user_openid") or "")

    if chat_type == CHAT_TYPE_GROUP and group_openid:
        return InteractionClick(
            event_id=event_id,
            text=text[:MAX_CLICK_TEXT],
            channel="group",
            channel_id=str(data.get("group_id") or group_openid),
            user_id=str(data.get("group_member_openid") or ""),
            target_openid=group_openid,
            chat_type=chat_type,
        )

    if chat_type == CHAT_TYPE_C2C and user_openid:
        return InteractionClick(
            event_id=event_id,
            text=text[:MAX_CLICK_TEXT],
            channel="direct",
            channel_id="",
            user_id=user_openid,
            target_openid=user_openid,
            chat_type=chat_type,
        )

    return None


def interaction_session_key(click: InteractionClick) -> str:
    """与 :func:`stellar.conversation.memory.build_session_key` 同规则，便于对齐历史。"""
    user_id = click.user_id or "unknown"
    if click.channel == "direct":
        return f"direct:{user_id}"
    if click.channel_id:
        return f"group:{click.channel_id}:{user_id}"
    return f"unknown:{user_id}"


__all__ = [
    "BUTTON_EXPIRED_REPLY",
    "CHAT_TYPE_C2C",
    "CHAT_TYPE_GUILD",
    "CHAT_TYPE_GROUP",
    "INTERACTION_BUTTON",
    "MAX_CLICK_TEXT",
    "InteractionClick",
    "interaction_session_key",
    "parse_interaction",
]
