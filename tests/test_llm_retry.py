"""LLM 重试策略：可重试类别、退避预算、以及「4xx 绝不重试」。

为什么要单独测：重试写错有两种典型翻车方式，都不会报错——

1. 该重试的没重试（429 直接降级成「我这边有点故障」，用户看到的是故障）；
2. 不该重试的重试了（400 参数错误重试 3 次，把一次错误变成三次延迟 + 三倍账单）。

还有一条隐含约束：重试**不能突破**调用方给的总预算，否则 Agent 层的
``total_timeout_s`` 会被「重试 N 次 × 每次 timeout」冲破，整轮兜底形同虚设。
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import httpx2
import openai
import pytest

from stellar.config import LLMConfig
from stellar.core.contracts import ChatMessage
from stellar.core.errors import LLMError, LLMTimeout
from stellar.integrations.llm import OpenAICompatibleClient, backoff_seconds

USER = [ChatMessage(role="user", content="hi")]


# ---------------------------------------------------------------------------
# 异常构造（真实 SDK 类型，不 mock 类本身）
# ---------------------------------------------------------------------------


def _request() -> httpx2.Request:
    return httpx2.Request("POST", "http://test.invalid/v1/chat/completions")


def _rate_limit(retry_after: str | None = "0.01") -> openai.RateLimitError:
    headers = {"retry-after": retry_after} if retry_after else {}
    response = httpx2.Response(429, headers=headers, request=_request())
    return openai.RateLimitError("limited", response=response, body=None)


def _server_error() -> openai.InternalServerError:
    response = httpx2.Response(500, request=_request())
    return openai.InternalServerError("boom", response=response, body=None)


def _bad_request() -> openai.BadRequestError:
    response = httpx2.Response(400, request=_request())
    return openai.BadRequestError("bad", response=response, body=None)


def _auth_error() -> openai.AuthenticationError:
    response = httpx2.Response(401, request=_request())
    return openai.AuthenticationError("no", response=response, body=None)


def _ok(text: str = "答案") -> Any:
    """构造一个 ``parse_chat_response`` 能吃下的响应。"""
    message = SimpleNamespace(content=text, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")])


class _ScriptedCompletions:
    """按脚本吐响应或异常，并记录尝试次数。"""

    def __init__(self, steps: list[Any]) -> None:
        self._steps = list(steps)
        self.calls = 0

    async def create(self, **kwargs: Any) -> Any:
        self.calls += 1
        if not self._steps:
            raise AssertionError(f"脚本已用尽（第 {self.calls} 次调用）")
        step = self._steps.pop(0)
        if isinstance(step, BaseException):
            raise step
        if callable(step):
            return await step(**kwargs)
        return step


def _client(steps: list[Any], **overrides: Any) -> tuple[OpenAICompatibleClient, _ScriptedCompletions]:
    """构造一个绕过网络的客户端（只替换底层 completions 资源）。"""
    payload: dict[str, Any] = {
        "timeout_s": 5.0,
        "max_retries": 2,
        "retry_base_s": 0.01,
        **overrides,
    }
    client = OpenAICompatibleClient(api_key="k", model="m", cfg=LLMConfig(**payload))
    script = _ScriptedCompletions(steps)
    client._client = SimpleNamespace(chat=SimpleNamespace(completions=script))
    return client, script


# ---------------------------------------------------------------------------
# 退避纯函数
# ---------------------------------------------------------------------------


def test_backoff_returns_zero_when_budget_too_small() -> None:
    """预算不足以再发一次请求时，返回 0 表示「别重试了」。"""
    assert backoff_seconds(1, 0.5, 0.01) == 0.0


def test_backoff_returns_zero_when_disabled() -> None:
    """``retry_base_s=0`` 等价于关掉重试。"""
    assert backoff_seconds(1, 0.0, 10.0) == 0.0


def test_backoff_prefers_retry_after_hint() -> None:
    """服务端给了 Retry-After 就听它的（在预算内）。"""
    assert backoff_seconds(1, 0.5, 10.0, hint=2.0) == 2.0


def test_backoff_gives_up_when_hint_exceeds_budget() -> None:
    """Retry-After 比预算还长：等完也发不出去，直接放弃。"""
    assert backoff_seconds(1, 0.5, 1.0, hint=5.0) == 0.0


def test_backoff_grows_exponentially_with_jitter() -> None:
    """指数增长，且带 0.5~1.5 倍抖动（防多会话同时重试形成振荡）。"""
    first = backoff_seconds(1, 0.5, 100.0)
    second = backoff_seconds(2, 0.5, 100.0)

    assert 0.25 <= first <= 0.75, first
    assert 0.50 <= second <= 1.50, second


# ---------------------------------------------------------------------------
# 可重试类别
# ---------------------------------------------------------------------------


async def test_retries_on_rate_limit_then_succeeds() -> None:
    """429 是抖动的常态：重试一次就拿到答案，用户不该看到故障文案。"""
    client, script = _client([_rate_limit(), _ok("答上了")])

    result = await client.complete(USER, [], timeout_s=5.0)

    assert result.text == "答上了"
    assert script.calls == 2


async def test_retries_on_rate_limit_without_retry_after() -> None:
    """服务端没给 Retry-After 时退回指数退避，不能因此不重试。"""
    client, script = _client([_rate_limit(None), _ok()])

    await client.complete(USER, [], timeout_s=5.0)

    assert script.calls == 2


async def test_retries_on_server_error() -> None:
    """5xx 是服务端临时故障，重试是合理的。"""
    client, script = _client([_server_error(), _ok()])

    result = await client.complete(USER, [], timeout_s=5.0)

    assert result.text == "答案"
    assert script.calls == 2


async def test_exhausted_retries_surface_last_error() -> None:
    """1 次初始 + 2 次重试后仍失败 → 抛 LLMError，尝试次数正好是 3。"""
    client, script = _client([_server_error() for _ in range(3)])

    with pytest.raises(LLMError):
        await client.complete(USER, [], timeout_s=5.0)

    assert script.calls == 3


async def test_zero_retries_disables_retry() -> None:
    """``max_retries=0`` 时一次失败就上抛。"""
    client, script = _client([_server_error(), _ok()], max_retries=0)

    with pytest.raises(LLMError):
        await client.complete(USER, [], timeout_s=5.0)

    assert script.calls == 1


# ---------------------------------------------------------------------------
# 不可重试类别
# ---------------------------------------------------------------------------


async def test_bad_request_is_not_retried() -> None:
    """400 是参数错误：重试只会把同样的错误再花一次钱。"""
    client, script = _client([_bad_request(), _ok()])

    with pytest.raises(LLMError):
        await client.complete(USER, [], timeout_s=5.0)

    assert script.calls == 1


async def test_auth_error_is_not_retried() -> None:
    """401 是凭据问题：重试一万次也是 401。"""
    client, script = _client([_auth_error(), _ok()])

    with pytest.raises(LLMError):
        await client.complete(USER, [], timeout_s=5.0)

    assert script.calls == 1


# ---------------------------------------------------------------------------
# 预算约束
# ---------------------------------------------------------------------------


async def test_retry_never_exceeds_timeout_budget() -> None:
    """超时用尽预算后不再重试：整轮耗时受 timeout_s 约束，不是 N 倍。"""

    async def slow(**_: Any) -> Any:
        await asyncio.sleep(5)
        return _ok()

    client, script = _client([slow for _ in range(10)], timeout_s=0.15, max_retries=5)
    started = time.monotonic()

    with pytest.raises(LLMTimeout):
        await client.complete(USER, [], timeout_s=0.15)

    elapsed = time.monotonic() - started

    assert elapsed < 0.6, f"重试突破了总预算：{elapsed:.2f}s（预算 0.15s）"
    assert script.calls == 1, "预算耗尽后不该再发起尝试"


async def test_retry_after_longer_than_budget_skips_retry() -> None:
    """Retry-After 超出预算时立即失败，而不是干等完再失败。"""
    client, script = _client([_rate_limit("30"), _ok()], timeout_s=0.5)

    started = time.monotonic()
    with pytest.raises(LLMError):
        await client.complete(USER, [], timeout_s=0.5)
    elapsed = time.monotonic() - started

    assert elapsed < 0.5, f"不该按 Retry-After 干等：{elapsed:.2f}s"
    assert script.calls == 1
