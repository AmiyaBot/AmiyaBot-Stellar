"""MCP 冒烟测试：需要真实服务端可达，默认不打。

运行方式：``pytest -m integration``
服务端取自本机 ``config.yaml``；没有配置文件或不可达时 ``skip``，离线环境不受影响。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from stellar.config import DEFAULT_CONFIG_PATH, ServerConfig, Settings, load_settings
from stellar.integrations.mcp.client import StreamableHTTPToolProvider, proxy_label

pytestmark = pytest.mark.integration


def _settings() -> Settings:
    """本机 ``config.yaml``：MCP 地址只在这一个来源里，没有就跳过。"""
    if not Path(DEFAULT_CONFIG_PATH).is_file():
        pytest.skip("没有 config.yaml，跳过冒烟测试")
    return load_settings(config_path=DEFAULT_CONFIG_PATH)


def _provider(settings: Settings) -> StreamableHTTPToolProvider:
    return StreamableHTTPToolProvider(settings.enabled_servers(), auth_token=settings.behavior.mcp.auth_token)


async def test_probe_reports_search_tool() -> None:
    """真实 initialize + list_tools：``search`` 必须存在，且能取到 instructions。"""
    settings = _settings()
    server_name = settings.enabled_servers()[0].name
    provider = _provider(settings)
    try:
        report = await provider.probe()
    finally:
        await provider.aclose()

    probe = report.servers.get(server_name)
    if not report.ok or probe is None:
        reason = f"MCP 服务端不可达，跳过冒烟测试：{getattr(probe, 'error', '无探测结果')}"
        pytest.skip(reason)

    assert probe.ok is True
    assert "search" in probe.tool_names, f"工具清单里没有 search：{probe.tool_names}"
    assert probe.tool_count == len(probe.tool_names)
    assert probe.tool_count >= 10, f"工具数量少于预期：{probe.tool_count}"
    assert probe.instructions, "应捕获服务端 instructions"
    assert "search" in probe.instructions


async def test_search_tool_schema_requires_query() -> None:
    """工具 schema 必须运行时取自 ``list_tools()``：``search`` 的必填项是 ``query``。"""
    settings = _settings()
    provider = _provider(settings)
    try:
        async with provider.open_sessions() as sessions:
            if not sessions:
                pytest.skip("MCP 服务端不可达（open_sessions 返回空列表），跳过冒烟测试")
            tools = await sessions[0].list_tools()
    finally:
        await provider.aclose()

    by_name = {tool.name: tool for tool in tools}
    assert "search" in by_name, f"工具清单里没有 search：{sorted(by_name)}"

    schema = by_name["search"].input_schema
    assert schema.get("type") == "object"
    assert schema.get("required") == ["query"], "search 的必填项应为 query"


async def test_call_tool_returns_text_payload() -> None:
    """端到端调用一次 ``search``，结果应是非空纯文本且不是错误。"""
    settings = _settings()
    provider = _provider(settings)
    try:
        async with provider.open_sessions() as sessions:
            if not sessions:
                pytest.skip("MCP 服务端不可达（open_sessions 返回空列表），跳过冒烟测试")
            session = sessions[0]
            result = await session.call("search", {"query": "银灰"}, timeout_s=15.0)
    finally:
        await provider.aclose()

    assert result.is_error is False, f"工具返回错误：{result.text[:200]}"
    assert result.text.strip(), "工具结果不应为空"
    assert "银灰" in result.text


def test_default_config_bypasses_env_proxy() -> None:
    """默认 ``use_env_proxy=False`` → 日志维度为 ``proxy=off``。"""
    assert ServerConfig().use_env_proxy is False
    assert proxy_label(ServerConfig()) == "off"
