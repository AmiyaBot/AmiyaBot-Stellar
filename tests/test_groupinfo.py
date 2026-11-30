"""群名称解析：成功缓存、失败缓存、11253 熔断，以及控制台线程的同步入口。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from stellar.integrations.qq.channel import AmiyaBotReplyChannel
from stellar.integrations.qq.groupinfo import GroupInfoCache, GroupNameDirectory
from stellar.webui.server import _State


class _FakeAPI:
    """按群返回预置响应；``responses`` 里的异常会被 ``get_group_info`` 抛出。"""

    def __init__(self, responses: dict[str, Any] | Any) -> None:
        self._responses = responses if isinstance(responses, dict) else {"*": responses}
        self.calls: list[str] = []

    async def get_group_info(self, group_id: str) -> Any:
        self.calls.append(group_id)
        value = self._responses.get(group_id, self._responses.get("*"))
        if isinstance(value, Exception):
            raise value
        return value


@pytest.mark.asyncio
async def test_group_name_is_cached() -> None:
    cache = GroupInfoCache()
    api = _FakeAPI({"*": {"group_name": "读书分享会"}})
    cache.bind(api)

    assert await cache.get("g1") == "读书分享会"
    assert await cache.get("g1") == "读书分享会"
    assert api.calls == ["g1"], "第二次应命中缓存"
    assert cache.cached("g1") == "读书分享会"


@pytest.mark.asyncio
async def test_permission_error_trips_the_breaker() -> None:
    """11253 是所有群共用的失败：第二次请求不能再打接口。"""
    cache = GroupInfoCache()
    api = _FakeAPI({"*": {"code": 11253, "message": "应用无接口访问权限"}})
    cache.bind(api)

    assert await cache.get("g1") == ""
    assert "11253" in cache.error

    assert await cache.get("g2") == ""
    assert api.calls == ["g1"], "熔断期内不应再请求"


@pytest.mark.asyncio
async def test_failure_is_cached() -> None:
    cache = GroupInfoCache()
    api = _FakeAPI(TimeoutError("slow"))
    cache.bind(api)

    assert await cache.get("g1") == ""
    assert await cache.get("g1") == ""
    assert api.calls == ["g1"], "失败也要缓存，避免翻一次页等一次超时"


@pytest.mark.asyncio
async def test_empty_name_is_treated_as_failure() -> None:
    cache = GroupInfoCache()
    cache.bind(_FakeAPI({"*": {"group_openid": "g1"}}))

    assert await cache.get("g1") == ""
    assert cache.error == ""


@pytest.mark.asyncio
async def test_unbound_api_degrades_quietly() -> None:
    cache = GroupInfoCache()

    assert await cache.get("g1") == ""
    assert "尚未就绪" in cache.error


@pytest.mark.asyncio
async def test_resolve_many_dedupes() -> None:
    cache = GroupInfoCache()
    api = _FakeAPI({"g1": {"group_name": "群一"}, "g2": {"group_name": "群二"}})
    cache.bind(api)

    names = await cache.resolve_many(["g1", "g1", "g2", "", "g1"])

    assert names == {"g1": "群一", "g2": "群二"}
    assert api.calls == ["g1", "g2"]


@pytest.mark.asyncio
async def test_directory_resolves_from_console_thread() -> None:
    """控制台是同步线程：必须能投递回事件循环并拿到结果。"""
    cache = GroupInfoCache()
    cache.bind(_FakeAPI({"g1": {"group_name": "群一"}}))
    directory = GroupNameDirectory(cache, asyncio.get_running_loop())

    names, error = await asyncio.to_thread(directory.resolve, ["g1"])
    assert names == {"g1": "群一"}
    assert error == ""


@pytest.mark.asyncio
async def test_directory_without_loop_reports_reason() -> None:
    directory = GroupNameDirectory(GroupInfoCache(), None)

    names, error = await asyncio.to_thread(directory.resolve, ["g1"])
    assert names == {}
    assert "未就绪" in error


@pytest.mark.asyncio
async def test_channel_binds_api_for_group_directory() -> None:
    """装配根只调一次 ``bind_api``：群状态与群名必须同时拿到 api。"""
    channel = AmiyaBotReplyChannel()
    channel.bind_api(_FakeAPI({"*": {"group_name": "读书分享会"}}))

    names, error = await asyncio.to_thread(
        channel.group_directory(asyncio.get_running_loop()).resolve, ["g1"]
    )

    assert names == {"g1": "读书分享会"}
    assert error == ""


class _StubDirectory:
    def __init__(self, names: dict[str, str], error: str = "") -> None:
        self.names = names
        self.error = error
        self.seen: list[str] = []

    def resolve(self, group_ids: list[str]) -> tuple[dict[str, str], str]:
        self.seen = list(group_ids)
        return self.names, self.error


def test_state_group_names_uses_injected_directory(tmp_path: Path) -> None:
    state = _State(config_path=tmp_path / "config.yaml", settings=None, started_at=0.0)
    directory = _StubDirectory({"g1": "群一"})
    state.group_directory = directory

    body = state.group_names(["g1", "g2"])

    assert body == {"ok": True, "names": {"g1": "群一"}, "error": ""}
    assert directory.seen == ["g1", "g2"]


def test_state_group_names_without_directory_returns_reason(tmp_path: Path) -> None:
    state = _State(config_path=tmp_path / "config.yaml", settings=None, started_at=0.0)

    body = state.group_names(["g1"])

    assert body["ok"] is True
    assert body["names"] == {}
    assert "未连上机器人" in body["error"]
