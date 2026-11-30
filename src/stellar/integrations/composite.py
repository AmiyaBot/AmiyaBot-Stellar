"""把「额外的工具会话」与 MCP 会话合成同一个 ``ToolProvider``。

为什么需要这一层：工具来源已经不止一个（MCP 服务 + 内置的 web 搜索/抓取），
但 ``Agent`` 只认一个 ``ToolProvider``。合成层让 Agent 保持「我只拿到一组会话」
这个简单假设——下次再加一个工具来源（本地文件、内部 HTTP API）时，
改动只发生在装配根，不用碰 Agent 循环。

约定：``probe()`` 只反映 **MCP 侧**。web 工具不需要探活，第一次调用失败会变成
一句「搜索不可用」，不该把整个知识库判成不可用。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager

from stellar.core.contracts import ProbeReport, ToolProvider, ToolSession
from stellar.core.logging import get_logger

_log = get_logger(stage="tool")


class CompositeToolProvider:
    """主提供方（MCP）+ 若干固定会话（内置工具）的组合。"""

    def __init__(self, primary: ToolProvider, extras: Sequence[ToolSession] = ()) -> None:
        self._primary = primary
        self._extras: list[ToolSession] = list(extras)

    @property
    def primary(self) -> ToolProvider:
        """被包装的主提供方（装配根偶尔需要直接访问它）。"""
        return self._primary

    @property
    def extras(self) -> list[ToolSession]:
        """当前挂着的内置会话（热重载据此判断「搜索是不是开着」）。"""
        return list(self._extras)

    def replace_extras(self, extras: Sequence[ToolSession]) -> list[ToolSession]:
        """换掉内置会话，返回被换下来的那一批。

        返回旧会话而不是就地关闭：它们可能还有在飞的请求，关不关、何时关由调用方定。
        """
        previous = self._extras
        self._extras = list(extras)
        return previous

    @asynccontextmanager
    async def open_sessions(self) -> AsyncIterator[list[ToolSession]]:
        """打开一组会话：MCP 的 run-scoped 会话 + 常驻的内置工具会话。

        内置会话是常驻的（HTTP 连接池复用），所以**不在这里关闭**——
        生命周期归 :meth:`aclose`，随进程退出一起收。
        """
        # 内置工具会话是常驻的，但有「每轮状态」（如单轮调用配额），
        # 所以在这里显式通知一次「新一轮开始了」。实现方没有这个方法就跳过。
        for extra in self._extras:
            starter = getattr(extra, "begin_run", None)
            if not callable(starter):
                continue
            try:
                starter()
            except Exception as exc:  # 开轮通知失败不该挡住这一轮
                _log.warning(
                    f"begin_run failed server={getattr(extra, 'server', '?')} "
                    f"err={type(exc).__name__}: {exc}"
                )
        async with self._primary.open_sessions() as sessions:
            yield [*sessions, *self._extras]

    async def probe(self) -> ProbeReport:
        """只探 MCP 侧（web 工具没有探活概念）。"""
        return await self._primary.probe()

    async def aclose(self) -> None:
        """先关主提供方，再关内置会话；任何一步失败都不阻塞后面的关闭。"""
        try:
            await self._primary.aclose()
        except Exception as exc:  # 关闭失败只记日志
            _log.warning(f"primary provider close failed err={type(exc).__name__}: {exc}")
        for extra in self._extras:
            closer = getattr(extra, "aclose", None)
            if closer is None:
                continue
            try:
                await closer()
            except Exception as exc:
                _log.warning(
                    f"extra session close failed server={getattr(extra, 'server', '?')} "
                    f"err={type(exc).__name__}: {exc}"
                )


__all__ = ["CompositeToolProvider"]
