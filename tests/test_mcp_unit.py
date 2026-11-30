"""MCP 客户端单元测试（离线）：结果归一化、异常组拆解与断线重连。

这些用例不联网：``_McpToolSession`` 的底层 ``Client`` 用假对象替代，
重连用的 ``_open_with_retry`` 用假上下文管理器替换。
"""

from __future__ import annotations

import asyncio
import builtins
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import anyio
import pytest

import stellar.integrations.mcp.client as mcp_mod
from stellar.config import ServerConfig
from stellar.core.errors import MCPUnavailable
from stellar.integrations.mcp.client import _as_connection_error, _McpToolSession, _normalize_text_blocks

# Python 3.10 没有内建 BaseExceptionGroup，相关用例跳过（项目声称支持 3.10+）
_BASE_EG = getattr(builtins, "BaseExceptionGroup", None)
requires_exception_group = pytest.mark.skipif(
    _BASE_EG is None, reason="当前解释器没有 BaseExceptionGroup（Python 3.10）"
)


# ---------------------------------------------------------------------------
# 假的 MCP 客户端与结果对象
# ---------------------------------------------------------------------------


class _TextBlock:
    """``mcp.types.TextContent`` 的最小替身。"""

    type = "text"

    def __init__(self, text: str) -> None:
        self.text = text


class _ImageBlock:
    """非文本内容块（图片/资源），应被降级为占位符。"""

    type = "image"


class _CallResult:
    """``CallToolResult`` 的最小替身。"""

    def __init__(
        self,
        content: list[Any] | None = None,
        *,
        is_error: bool = False,
        structured: Any = None,
    ) -> None:
        self.content = content if content is not None else []
        self.is_error = is_error
        self.structured_content = structured


class _FakeClient:
    """假 Client：可指定返回结果或抛出的异常，并记录调用次数。"""

    def __init__(self, *, result: Any = None, error: BaseException | None = None) -> None:
        self._result = result
        self._error = error
        self.calls: list[dict[str, Any]] = []

    async def call_tool(self, name: str, arguments: Any, read_timeout_seconds: Any = None) -> Any:
        self.calls.append({"name": name, "arguments": arguments})
        if self._error is not None:
            raise self._error
        return self._result


def _session(client: _FakeClient, *, max_retry: int = 1) -> _McpToolSession:
    server = ServerConfig(name="amiya", url="http://127.0.0.1:9/mcp", max_retry=max_retry, timeout_ms=2000)
    return _McpToolSession(server, client, auth_token=None)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# _normalize_text_blocks：内容归一化
# ---------------------------------------------------------------------------


def test_text_blocks_are_joined() -> None:
    """多个文本块按行拼接。"""
    assert _normalize_text_blocks([_TextBlock("第一段"), _TextBlock("第二段")]) == "第一段\n第二段"


def test_non_text_blocks_become_placeholder() -> None:
    """图片等非文本块降级为 `[已省略 N 个非文本内容]`，不丢信息也不带二进制。"""
    normalized = _normalize_text_blocks([_TextBlock("正文"), _ImageBlock(), _ImageBlock()])

    assert normalized.startswith("正文")
    assert "[已省略 2 个非文本内容]" in normalized


def test_empty_content_normalizes_to_empty_string() -> None:
    """空内容 → 空字符串（由上层决定是否回退到 structured_content）。"""
    assert _normalize_text_blocks([]) == ""


# ---------------------------------------------------------------------------
# _as_connection_error：异常组拆解
# ---------------------------------------------------------------------------


def test_plain_connection_error_is_returned_as_is() -> None:
    """本身就是连接类异常 → 原样返回。"""
    error = anyio.BrokenResourceError()

    assert _as_connection_error(error) is error


@requires_exception_group
def test_grouped_connection_error_is_unwrapped() -> None:
    """anyio 任务组包装后的断线（ExceptionGroup）必须能被识别出来。"""
    leaf = anyio.BrokenResourceError()
    group = ExceptionGroup("unhandled errors in a TaskGroup", [ValueError("无关"), leaf])

    assert _as_connection_error(group) is leaf


@requires_exception_group
def test_nested_groups_are_searched_recursively() -> None:
    """异常组可任意嵌套，需要递归下钻。"""
    leaf = ConnectionError("reset by peer")
    inner = ExceptionGroup("inner", [leaf])
    outer = ExceptionGroup("outer", [ExceptionGroup("middle", [inner])])

    assert _as_connection_error(outer) is leaf


@requires_exception_group
def test_group_without_connection_error_returns_none() -> None:
    """组里全是业务异常 → 返回 None（不触发重连）。"""
    group = ExceptionGroup("boom", [ValueError("x"), KeyError("y")])

    assert _as_connection_error(group) is None


def test_non_connection_error_returns_none() -> None:
    """普通异常 → None。"""
    assert _as_connection_error(ValueError("不是连接问题")) is None


# ---------------------------------------------------------------------------
# _McpToolSession.call：调用、归一化、重连
# ---------------------------------------------------------------------------


async def test_call_returns_normalized_text() -> None:
    """正常调用：结果被归一化成纯文本，且记录 is_error。"""
    client = _FakeClient(result=_CallResult([_TextBlock('{"ok":true}')]))
    session = _session(client)

    result = await session.call("search", {"query": "银灰"}, timeout_s=5.0)

    assert result.text == '{"ok":true}'
    assert result.is_error is False
    assert client.calls == [{"name": "search", "arguments": {"query": "银灰"}}]


async def test_call_marks_error_result() -> None:
    """服务端返回 is_error=True → 透传标记（由 Agent 侧加前缀回填）。"""
    client = _FakeClient(result=_CallResult([_TextBlock("参数缺失")], is_error=True))

    result = await _session(client).call("search", {}, timeout_s=5.0)

    assert result.is_error is True
    assert result.text == "参数缺失"


async def test_call_falls_back_to_structured_content() -> None:
    """没有文本块但有 structuredContent → 序列化成 JSON 文本。"""
    client = _FakeClient(result=_CallResult([], structured={"data": [1, 2]}))

    result = await _session(client).call("search", {}, timeout_s=5.0)

    assert result.text == '{"data": [1, 2]}'


@requires_exception_group
async def test_call_reconnects_on_grouped_connection_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """断线以 ExceptionGroup 形式抛出时，仍要重建会话重试一次并返回结果。"""
    broken = _FakeClient(error=ExceptionGroup("TaskGroup", [anyio.BrokenResourceError()]))
    recovered = _FakeClient(result=_CallResult([_TextBlock("重建后查询成功")]))
    session = _session(broken)
    opened: list[str] = []

    @asynccontextmanager
    async def _fake_open(server: ServerConfig, token: str | None) -> AsyncIterator[_FakeClient]:
        opened.append(server.name)
        yield recovered

    monkeypatch.setattr(mcp_mod, "_open_with_retry", _fake_open)

    result = await session.call("search", {"query": "银灰"}, timeout_s=5.0)

    assert result.text == "重建后查询成功"
    assert opened == ["amiya"], "应恰好重建一次会话"
    assert len(broken.calls) == 1 and len(recovered.calls) == 1


async def test_call_does_not_reconnect_on_business_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非连接类异常不重连，原样上抛（避免无意义的重试放大延迟）。"""
    opened: list[str] = []

    @asynccontextmanager
    async def _fake_open(server: ServerConfig, token: str | None) -> AsyncIterator[Any]:
        opened.append(server.name)
        yield _FakeClient()

    monkeypatch.setattr(mcp_mod, "_open_with_retry", _fake_open)
    session = _session(_FakeClient(error=ValueError("工具参数不合法")))

    with pytest.raises(ValueError):
        await session.call("search", {}, timeout_s=5.0)

    assert opened == [], "业务异常不应触发重连"


async def test_call_on_closed_session_reports_broken() -> None:
    """会话已失效 → 直接报 MCPUnavailable(is_broken=True)，不再去重连。"""
    session = _session(_FakeClient(result=_CallResult([_TextBlock("x")])))
    session.invalidate()

    with pytest.raises(MCPUnavailable) as excinfo:
        await session.call("search", {}, timeout_s=1.0)

    assert excinfo.value.is_broken is True


async def test_list_tools_on_closed_session_reports_broken() -> None:
    """``list_tools`` 同样受会话失效保护。"""
    session = _session(_FakeClient())
    session.invalidate()

    with pytest.raises(MCPUnavailable) as excinfo:
        await session.list_tools()

    assert excinfo.value.is_broken is True


async def test_list_tools_maps_sdk_tool_fields() -> None:
    """SDK 工具对象 → ``MCPToolInfo``（snake_case 字段名，缺失 schema 时兜底）。"""

    class _Tool:
        def __init__(self, name: str, description: str | None, schema: dict | None) -> None:
            self.name = name
            self.description = description
            self.input_schema = schema

    class _Listed:
        tools = [_Tool("search", "查实体", {"type": "object"}), _Tool("no_schema", None, None)]

    class _ListClient:
        async def list_tools(self) -> _Listed:
            return _Listed()

    session = _McpToolSession(
        ServerConfig(name="amiya", url="http://127.0.0.1:9/mcp"),
        _ListClient(),  # type: ignore[arg-type]
        None,
    )

    tools = await session.list_tools()

    assert [tool.name for tool in tools] == ["search", "no_schema"]
    assert tools[0].description == "查实体"
    assert tools[1].description == ""
    assert tools[1].input_schema == {"type": "object", "properties": {}}, "缺失 schema 要兜底为合法 object"
    assert all(tool.server == "amiya" for tool in tools)


# ---------------------------------------------------------------------------
# 二次失败与「不该重连」的边界
# ---------------------------------------------------------------------------


@requires_exception_group
async def test_reconnect_then_still_broken_is_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """重连建链成功但调用又断 → 收敛为 ``MCPUnavailable(is_broken=True)``。

    语义要点：二次失败**不能**把裸 ``ExceptionGroup`` 冒到 Agent —— 那样会被 Agent 的
    泛化兜底成「[工具执行失败: ExceptionGroup]」，用户会以为工具坏了，而实际是知识库连不上。
    """
    still_broken = _FakeClient(error=ExceptionGroup("TaskGroup", [anyio.BrokenResourceError()]))
    session = _session(_FakeClient(error=ExceptionGroup("TaskGroup", [anyio.EndOfStream()])))

    @asynccontextmanager
    async def _fake_open(server: ServerConfig, token: str | None) -> AsyncIterator[_FakeClient]:
        yield still_broken

    monkeypatch.setattr(mcp_mod, "_open_with_retry", _fake_open)

    with pytest.raises(MCPUnavailable) as excinfo:
        await session.call("search", {}, timeout_s=5.0)

    assert excinfo.value.is_broken is True
    assert "重连后仍失败" in str(excinfo.value)
    assert len(still_broken.calls) == 1, "重连后应恰好尝试一次，不做无限重试"


async def test_error_result_does_not_trigger_reconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``is_error=True`` 是「工具执行出错」而不是「连接故障」，绝不能触发重连。"""
    opened: list[str] = []

    @asynccontextmanager
    async def _fake_open(server: ServerConfig, token: str | None) -> AsyncIterator[Any]:
        opened.append(server.name)
        yield _FakeClient()

    monkeypatch.setattr(mcp_mod, "_open_with_retry", _fake_open)
    client = _FakeClient(result=_CallResult([_TextBlock("参数缺失")], is_error=True))

    result = await _session(client).call("search", {}, timeout_s=5.0)

    assert result.is_error is True
    assert opened == [], "is_error 结果不得触发会话重建"


@requires_exception_group
def test_cancellation_group_is_not_a_connection_error() -> None:
    """纯取消组不算连接故障（取消必须优先冒泡，不能被当成断线去重连）。"""
    group = BaseExceptionGroup("cancelled", [asyncio.CancelledError()])

    assert _as_connection_error(group) is None


# ---------------------------------------------------------------------------
# proxy_label：代理维度
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "use_env_proxy, proxy, expected",
    [
        (False, None, "off"),
        (True, None, "env"),
        (False, "http://127.0.0.1:7890", "explicit"),
        (True, "http://127.0.0.1:7890", "explicit"),
    ],
)
def test_proxy_label(use_env_proxy: bool, proxy: str | None, expected: str) -> None:
    """日志维度：显式代理优先于环境代理（与 config 的告警一致）。"""
    server = ServerConfig(name="amiya", use_env_proxy=use_env_proxy, proxy=proxy)
    assert mcp_mod.proxy_label(server) == expected


# ---------------------------------------------------------------------------
# 工具清单缓存：TTL 内应跨会话复用
# ---------------------------------------------------------------------------


class _CacheTool:
    name = "search"
    description = "查实体"
    input_schema = {"type": "object"}


class _CacheListed:
    tools = [_CacheTool()]


class _CountingListClient:
    """记录 ``list_tools`` 被真正调用了多少次。"""

    def __init__(self) -> None:
        self.count = 0

    async def list_tools(self) -> _CacheListed:
        self.count += 1
        return _CacheListed()


async def test_tool_list_is_cached_across_sessions() -> None:
    """共享缓存 + TTL 内：两个（run-scoped）会话只触发一次 list_tools。"""
    client = _CountingListClient()
    cache: dict[str, Any] = {}
    server = ServerConfig(name="amiya", url="http://127.0.0.1:9/mcp")

    first = _McpToolSession(server, client, None, cache)  # type: ignore[arg-type]
    second = _McpToolSession(server, client, None, cache)  # type: ignore[arg-type]

    assert [tool.name for tool in await first.list_tools()] == ["search"]
    assert [tool.name for tool in await second.list_tools()] == ["search"]

    assert client.count == 1, "TTL 内不应重复拉取工具清单"


async def test_tool_list_cache_can_be_disabled() -> None:
    """``tools_cache_ttl_s=0`` 退回旧行为：每次都要向服务端要。"""
    client = _CountingListClient()
    cache: dict[str, Any] = {}
    server = ServerConfig(name="amiya", url="http://127.0.0.1:9/mcp", tools_cache_ttl_s=0)

    await _McpToolSession(server, client, None, cache).list_tools()  # type: ignore[arg-type]
    await _McpToolSession(server, client, None, cache).list_tools()  # type: ignore[arg-type]

    assert client.count == 2
