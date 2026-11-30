"""按群选择 Agent：一个默认副本 + 每个模型配置一个运行副本。

为什么是「Agent 副本」而不是「每次换 LLM 参数」：一轮运行里模型客户端、``llm_cfg``
（超时/重试/思考档位）与提示词是一起用的，拆开传会把状态散到四处。副本共享同一个
工具提供方、并发闸门与记忆，只有模型账号不同，装配成本可以忽略。

一个群可以绑多套（兜底链）：前面的模型调用失败，调用方按 :meth:`chain_for_group`
的顺序换下一档。默认模型永远排在链尾——它不依赖任何配置项，是最后一道网。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from stellar.agent.agent import Agent


@dataclass(frozen=True)
class AgentRoute:
    """一次运行选中的模型配置与 Agent。"""

    # 模型配置 id；空串表示默认（未绑定或私聊）
    profile: str
    # 显示名，日志用
    name: str
    agent: Agent


def _as_chain(value: Any) -> tuple[str, ...]:
    """把 ``"p1"`` / ``["p1", "p2"]`` 统一成有序元组（旧配置是单值）。"""
    if isinstance(value, str):
        text = value.strip()
        return (text,) if text else ()
    if not isinstance(value, Sequence):
        return ()
    return tuple(str(item).strip() for item in value if str(item).strip())


class AgentPool:
    """把「群 → 模型配置链 → Agent」解析集中在一处。

    绑定只对群聊生效：私聊与频道没有群号，硬套一个群号只会误伤。
    绑定指向不存在的模型配置时跳过——启动期校验会拦住，运行期仍要兜底。
    """

    def __init__(
        self,
        default: Agent,
        agents: Mapping[str, Agent] | None = None,
        bindings: Mapping[str, Any] | None = None,
        names: Mapping[str, str] | None = None,
    ) -> None:
        self.default = default
        self.agents = dict(agents or {})
        self.bindings: dict[str, tuple[str, ...]] = {
            str(group).strip(): _as_chain(chain)
            for group, chain in (bindings or {}).items()
            if str(group).strip()
        }
        self.names = dict(names or {})

    @property
    def default_route(self) -> AgentRoute:
        return AgentRoute("", self.names.get("", "默认"), self.default)

    def _route_of(self, profile: str) -> AgentRoute | None:
        """按 id 取路由；空 id 就是默认，找不到的那套返回 ``None``（跳过）。"""
        if not profile:
            return self.default_route
        agent = self.agents.get(profile)
        if agent is None:
            return None
        return AgentRoute(profile, self.names.get(profile, profile), agent)

    def chain_for_group(self, group_id: str) -> list[AgentRoute]:
        """群的候选链：配置顺序在前，默认模型兜底在最后（不重复）。"""
        routes: list[AgentRoute] = []
        for profile in self.bindings.get((group_id or "").strip(), ()):
            route = self._route_of(profile)
            if route is None or any(item.profile == route.profile for item in routes):
                continue
            routes.append(route)
        if not routes or routes[-1].profile:
            routes.append(self.default_route)
        return routes

    def for_group(self, group_id: str) -> AgentRoute:
        """群的首选路由；未绑定或绑定失效时就是默认。"""
        return self.chain_for_group(group_id)[0]

    def resolve(self, channel: str, channel_id: str) -> AgentRoute:
        """按渠道解析：只有群聊看绑定，私聊与频道一律用默认。"""
        if channel != "group":
            return self.default_route
        return self.for_group(channel_id)

    def all_agents(self) -> list[Agent]:
        """全部副本（含默认），用于资源释放。"""
        return [self.default, *self.agents.values()]


__all__ = ["AgentPool", "AgentRoute"]
