"""群名称解析：把 ``group_openid`` 换成用户认得出的群名。

QQ 群消息只带 ``group_openid``，控制台里直接显示它，用户不知道是哪个群。
唯一的名称来源是 ``GET /v2/groups/{openid}/info``（见官方文档）；该接口需要白名单，
普通机器人会返回 **11253 应用无接口访问权限**，所以这里必须做到：

- 名称缓存 6 小时：群名不常改，控制台每次翻页都请求会打满 30 QPM；
- 失败也缓存 5 分钟：一次网络抖动不该让下一次翻页再等一遍；
- 11253 全局熔断 30 分钟：所有群都会失败，逐个试只是把同一份错误重复 N 次；
- 任何失败都只返回空串——群名是展示层信息，不能影响机器人回消息。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from stellar.core.logging import get_logger
from stellar.integrations.qq.payload import payload_dict

_log = get_logger(stage="qq")

# 群名 TTL：群名很少改，6 小时只影响「改了名多久后控制台才更新」
_NAME_TTL_S = 6 * 3600.0
# 单群失败 TTL：网络抖动、超时、5xx 都按这个冷却
_FAIL_TTL_S = 300.0
# 11253 全局限流：所有群都没权限，继续请求只是刷同一份错误
_PERMISSION_TTL_S = 1800.0
# 单次请求超时：控制台是同步等待，不能让它跟着网络一起卡住
_REQUEST_TIMEOUT_S = 2.5
# 并发上限：接口 30 QPM，一页最多几十个群，4 路足够且不会瞬时限流
_MAX_CONCURRENCY = 4


@dataclass(frozen=True)
class _Entry:
    """一个群的解析结果（成功或失败都缓存）。"""

    name: str
    error: str
    fetched_at: float


class GroupInfoCache:
    """按群缓存群名；失败同样缓存，11253 时整段时间不再请求。"""

    def __init__(
        self,
        *,
        ttl_s: float = _NAME_TTL_S,
        fail_ttl_s: float = _FAIL_TTL_S,
        permission_ttl_s: float = _PERMISSION_TTL_S,
    ) -> None:
        self._ttl = max(1.0, float(ttl_s))
        self._fail_ttl = max(1.0, float(fail_ttl_s))
        self._permission_ttl = max(1.0, float(permission_ttl_s))
        self._api: Any = None
        self._items: dict[str, _Entry] = {}
        self._unavailable_until = 0.0
        self._unavailable_reason = ""
        self._semaphore = asyncio.Semaphore(_MAX_CONCURRENCY)

    def bind(self, api: Any) -> None:
        """适配器就绪后绑定 API（与 ``GroupStateCache.bind`` 同一时机）。"""
        self._api = api

    @property
    def error(self) -> str:
        """当前是否有全局性失败（11253 / API 未绑定）。空串表示可用。"""
        return self._unavailable_reason if time.monotonic() < self._unavailable_until else ""

    def cached(self, group_id: str) -> str | None:
        """只读缓存；未命中、已过期或上次失败都返回 ``None``。"""
        entry = self._items.get(group_id)
        if entry is None or entry.error:
            return None
        if time.monotonic() - entry.fetched_at >= self._ttl:
            return None
        return entry.name

    async def get(self, group_id: str) -> str:
        """取群名；任何失败都返回空串（调用方显示短标识兜底）。"""
        target = (group_id or "").strip()
        if not target:
            return ""
        if not self._fresh(target):
            return self._items[target].name
        if self.error:
            return ""
        if self._api is None:
            self._unavailable_until = time.monotonic() + self._fail_ttl
            self._unavailable_reason = "机器人 API 尚未就绪"
            return ""

        async with self._semaphore:
            # 等锁期间可能已被别的请求填好，也可能刚被 11253 熔断
            if not self._fresh(target):
                return self._items[target].name
            if self.error:
                return ""
            name, error = await self._fetch(target)
            self._items[target] = _Entry(name=name, error=error, fetched_at=time.monotonic())
            if name:
                _log.info(f"group name group={target[:8]}… name={name!r}")
            else:
                _log.warning(f"group name failed group={target[:8]}… err={error or 'unknown'}")
            return name

    async def resolve_many(self, group_ids: Sequence[str]) -> dict[str, str]:
        """并发解析一批群名，只返回成功的项。"""
        unique: list[str] = []
        for raw in group_ids:
            text = str(raw or "").strip()
            if text and text not in unique:
                unique.append(text)
        if not unique:
            return {}
        results = await asyncio.gather(*(self.get(group_id) for group_id in unique), return_exceptions=True)
        names: dict[str, str] = {}
        for group_id, result in zip(unique, results, strict=True):
            if isinstance(result, str) and result:
                names[group_id] = result
        return names

    def _fresh(self, group_id: str) -> bool:
        """缓存是否需要刷新（失败项用更短的 TTL）。"""
        entry = self._items.get(group_id)
        if entry is None:
            return True
        ttl = self._fail_ttl if entry.error else self._ttl
        return time.monotonic() - entry.fetched_at >= ttl

    async def _fetch(self, group_id: str) -> tuple[str, str]:
        """请求一次群信息；返回 ``(名称, 错误)``，两者最多一个非空。"""
        try:
            raw = await asyncio.wait_for(self._api.get_group_info(group_id), timeout=_REQUEST_TIMEOUT_S)
        except Exception as exc:  # 展示层失败一律降级
            return "", type(exc).__name__

        raw_error = getattr(raw, "error", None)
        if raw_error is not None:
            return "", type(raw_error).__name__

        data = payload_dict(raw)
        if data is None:
            return "", "unexpected_response"

        code = data.get("code")
        if code not in (None, 0, "0"):
            message = str(data.get("message") or data.get("msg") or "").strip()
            reason = f"{code} {message}".strip()
            if str(code) == "11253":
                self._unavailable_until = time.monotonic() + self._permission_ttl
                self._unavailable_reason = "11253 应用无接口访问权限（群信息接口需要白名单）"
            return "", reason

        name = str(data.get("group_name") or "").strip()
        if not name:
            return "", "empty_group_name"
        return name, ""


class GroupNameDirectory:
    """控制台线程的同步入口：把批量解析投递回机器人事件循环。

    控制台是 ``ThreadingHTTPServer``（同步线程），而 API 客户端属于主事件循环；
    直接 ``await`` 不行，所以用 ``run_coroutine_threadsafe`` 投递并限时等待。
    """

    def __init__(
        self,
        cache: GroupInfoCache,
        loop: asyncio.AbstractEventLoop | None,
        *,
        timeout_s: float = 4.0,
    ) -> None:
        self._cache = cache
        self._loop = loop
        self._timeout = max(0.5, float(timeout_s))

    @property
    def error(self) -> str:
        return self._cache.error

    def resolve(self, group_ids: Sequence[str]) -> tuple[dict[str, str], str]:
        """返回 ``(群名映射, 全局错误)``；失败时映射为空，调用方用短标识兜底。"""
        ids = [str(item or "").strip() for item in group_ids]
        ids = [item for item in ids if item]
        if not ids:
            return {}, self._cache.error

        loop = self._loop
        if loop is None or loop.is_closed():
            return {}, "群名称解析未就绪（控制台未连上机器人）"
        try:
            if asyncio.get_running_loop() is loop:
                # 理论上不会走到：控制台在独立线程。真走到这里也只能放弃，
                # 在事件循环里同步等待自己会一直等到超时。
                return {}, "群名称解析不能阻塞事件循环"
        except RuntimeError:
            pass

        future: asyncio.Future[dict[str, str]] | None = None
        try:
            future = asyncio.run_coroutine_threadsafe(self._cache.resolve_many(ids), loop)
            names = future.result(timeout=self._timeout)
        except Exception as exc:  # 展示层失败一律降级
            if future is not None:
                future.cancel()
            return {}, self._cache.error or f"群名称解析失败（{type(exc).__name__}）"
        return names, self._cache.error


__all__ = ["GroupInfoCache", "GroupNameDirectory"]
