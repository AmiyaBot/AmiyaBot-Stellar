"""群维度状态：机器人在某个群的配置探测与缓存。

``GET /v2/groups/{openid}/bot_state`` 一次给两个答案——「能不能主动发言」和
「我是不是被 @ 的那个」——两条链路都要用，所以缓存必须共享一份。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

from stellar.core.logging import get_logger
from stellar.integrations.qq.payload import payload_dict

_log = get_logger(stage="qq")


@dataclass(frozen=True)
class GroupState:
    """机器人在某个群里的配置状态（``GET /v2/groups/{openid}/bot_state``）。

    对应客户端「机器人设置」里的两个开关：

    - ``allow_proactive_msg`` ←「机器人主动在群聊内发言」
    - ``recv_msg_setting`` ←「机器人可获取的群聊消息范围」
      （``all`` / ``only_mention`` / ``mention_and_context``）

    ``error`` 非空表示探测失败（无权限 11253、网络故障等）。失败按「不支持主动」处理，
    但**失败结果同样要缓存**：这个接口限 30 QPM，每条消息都重试会把自己的额度打满。
    """

    allow_proactive_msg: bool = False
    recv_msg_setting: str = ""
    member_role: str = ""
    # 机器人在该群的成员 openid。用来精确判断「这条消息 @ 的是不是我」——
    # 群里有第二个机器人时，框架会把 mentions 里任意一个 bot 当成自己（见 conversation.at）。
    member_openid: str = ""
    error: str | None = None

    @property
    def ok(self) -> bool:
        """探测是否成功（不代表能力可用，只代表拿到了真实配置）。"""
        return self.error is None


class GroupStateCache:
    """按群缓存 :class:`GroupState`；TTL 内不重复请求，失败结果同样缓存。

    为什么需要它：同一个群 10 分钟内的配置不会变，而每条消息的第一片都要判断
    「能不能发主动消息」。不缓存就是每条消息一次 API 调用，30 QPM 撑不住。
    """

    def __init__(self, ttl_s: float = 600.0) -> None:
        self._ttl = max(1.0, float(ttl_s))
        self._api: Any = None
        self._items: dict[str, tuple[float, GroupState]] = {}

    def bind(self, api: Any) -> None:
        """绑定适配器 API。

        通道在装配根（``app.py``）创建时还没有 api——它要到 ``gateway`` 建 Bot 时
        才会出现，所以只能延迟绑定。
        """
        self._api = api

    def cached(self, group_openid: str) -> GroupState | None:
        """只读缓存（不触发请求）；未探测或已过期返回 ``None``。"""
        item = self._items.get(group_openid)
        if item is None:
            return None
        fetched_at, state = item
        return None if time.monotonic() - fetched_at >= self._ttl else state

    async def get(self, group_openid: str) -> GroupState:
        """取群状态（缓存优先，过期才真正请求一次）。"""
        if not group_openid:
            return GroupState(error="no_group_id")
        cached = self.cached(group_openid)
        if cached is not None:
            return cached

        state = await self._fetch(group_openid)
        self._items[group_openid] = (time.monotonic(), state)
        _log.info(
            f"group state group={group_openid[:8]}… allow_proactive={state.allow_proactive_msg} "
            f"recv={state.recv_msg_setting or '-'} role={state.member_role or '-'} "
            f"err={state.error or '-'}"
        )
        return state

    async def _fetch(self, group_openid: str) -> GroupState:
        if self._api is None:
            return GroupState(error="api_not_bound")
        try:
            raw = await asyncio.wait_for(self._api.get_group_bot_state(group_openid), timeout=5.0)
        except Exception as exc:  # 探测失败只降级，绝不能影响发消息
            return GroupState(error=type(exc).__name__)

        data = payload_dict(raw)
        if data is None:
            return GroupState(error="unexpected_response")
        return GroupState(
            allow_proactive_msg=bool(data.get("allow_proactive_msg")),
            recv_msg_setting=str(data.get("recv_msg_setting") or ""),
            member_role=str(data.get("member_role") or ""),
            member_openid=str(data.get("member_openid") or ""),
        )


__all__ = ["GroupState", "GroupStateCache"]
