"""按会话选择 Agent：角色预设路由 + 每日轮次降级。

一个群/私聊绑的角色预设决定对话模型；默认角色预设永远排在链尾，是对漏洞的
最后一道网。每日对话轮数超过阈值后切到降级模型。

为什么是「Agent 副本」而不是「每次换 LLM 参数」：一轮运行里模型客户端、``llm_cfg``
（超时/重试/思考档位）与提示词是一起用的，拆开传会把状态散到四处。副本共享同一个
工具提供方、并发闸门与记忆，只有模型账号不同，装配成本可以忽略。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from stellar.agent.agent import Agent
from stellar.config.models import DEFAULT_PRESET_ID, DEFAULT_PRESET_NAME, ProfilesSection
from stellar.core.contracts import LLMClient
from stellar.core.quota import ChatQuotaTracker


@dataclass(frozen=True)
class AgentRoute:
    """一次运行选中的模型配置与 Agent。"""

    # 模型配置 id；空串表示默认（未绑定或私聊）
    profile: str
    # 显示名，日志用
    name: str
    agent: Agent


@dataclass
class ChatRoutePlan:
    """一次会话解析出的完整路由计划（含降级状态与配额）。"""

    preset_id: str
    preset_name: str
    routes: list[AgentRoute] = field(default_factory=list)
    downgraded: bool = False
    used: int = 0
    max_turns: int = 0
    downgrade_model: str = ""


def _as_chain(value: Any) -> tuple[str, ...]:
    """把 ``"p1"`` / ``["p1", "p2"]`` 统一成有序元组（旧配置是单值）。"""
    if isinstance(value, str):
        text = value.strip()
        return (text,) if text else ()
    if not isinstance(value, Sequence):
        return ()
    return tuple(str(item).strip() for item in value if str(item).strip())


class AgentPool:
    """把「会话 → 角色预设 → Agent」解析集中在一处。

    绑定指向不存在的模型配置时跳过——启动期校验会拦住，运行期仍要兜底。
    未提供 ``profiles`` 时保留旧的群绑定/生效组合逻辑，便于旧调用与单测迁移。
    """

    def __init__(
        self,
        default: Agent,
        agents: Mapping[str, Agent] | None = None,
        bindings: Mapping[str, Any] | None = None,
        names: Mapping[str, str] | None = None,
        roles: Mapping[str, str] | None = None,
        active: str = "",
        profiles: ProfilesSection | None = None,
        quota: ChatQuotaTracker | None = None,
        llm_clients: Mapping[str, LLMClient] | None = None,
    ) -> None:
        self.default = default
        self.agents = dict(agents or {})
        self.bindings: dict[str, tuple[str, ...]] = {
            str(group).strip(): _as_chain(chain)
            for group, chain in (bindings or {}).items()
            if str(group).strip()
        }
        self.names = dict(names or {})
        # 未绑定群的对话模型：空串表示「直接用默认」，不必多一条查找路径
        self.active = str(active or "").strip()
        # 角色 → 预设 id。空值不登记：没配就是「用默认」，不需要多一条查找路径
        self.roles: dict[str, str] = {
            str(role).strip(): str(profile).strip()
            for role, profile in (roles or {}).items()
            if str(role).strip() and str(profile).strip()
        }
        self.profiles = profiles
        self.quota = quota
        self.llm_clients: dict[str, LLMClient] = dict(llm_clients or {})

    def update_profiles(
        self,
        profiles: ProfilesSection,
        *,
        agents: Mapping[str, Agent],
        names: Mapping[str, str],
        llm_clients: Mapping[str, LLMClient] | None = None,
        default: Agent | None = None,
    ) -> None:
        """热重载：替换角色预设、副本与客户端，不重建整个池。"""
        self.profiles = profiles
        self.agents = dict(agents)
        self.names = dict(names)
        if llm_clients is not None:
            self.llm_clients = dict(llm_clients)
        if default is not None:
            self.default = default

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

    # ---------------------------------------------------------------- 路由计划

    def plan_for(self, channel: str, scope_id: str = "") -> ChatRoutePlan:
        """解析某会话的路由链、降级状态与当日配额。"""
        eff = self.profiles.effective_preset(channel, scope_id) if self.profiles is not None else None
        default_preset = self.profiles.default_preset() if self.profiles is not None else None
        used = self.quota.count(channel, scope_id) if (self.quota is not None and scope_id) else 0
        downgraded = bool(
            self.quota is not None
            and scope_id
            and eff is not None
            and self.quota.is_downgraded(
                channel,
                scope_id,
                enabled=eff.downgrade.enabled,
                model=eff.downgrade.model,
                max_turns=eff.downgrade.max_turns,
            )
        )
        if downgraded:
            candidate_ids = [
                eff.downgrade.model if eff is not None else "",
                default_preset.downgrade.model if default_preset is not None else "",
                default_preset.roles.chat if default_preset is not None else "",
            ]
        else:
            candidate_ids = [
                eff.roles.chat if eff is not None else "",
                default_preset.roles.chat if default_preset is not None else "",
                eff.downgrade.model if (eff is not None and eff.downgrade.enabled) else "",
            ]
        routes: list[AgentRoute] = []
        seen: set[str] = set()
        for pid in candidate_ids:
            key = str(pid or "").strip()
            if not key or key in seen:
                continue
            seen.add(key)
            route = self._route_of(key)
            if route is None or any(item.profile == route.profile for item in routes):
                continue
            routes.append(route)
        if not routes:
            routes = self._legacy_routes(channel, scope_id)
        return ChatRoutePlan(
            preset_id=eff.id if eff is not None else DEFAULT_PRESET_ID,
            preset_name=eff.name if eff is not None else DEFAULT_PRESET_NAME,
            routes=routes,
            downgraded=downgraded,
            used=used,
            max_turns=eff.downgrade.max_turns if eff is not None else 0,
            downgrade_model=eff.downgrade.model if eff is not None else "",
        )

    def _legacy_routes(self, channel: str, scope_id: str) -> list[AgentRoute]:
        if channel == "group":
            return self._legacy_chain_for_group(scope_id)
        return [self.default_route]

    def _legacy_chain_for_group(self, group_id: str) -> list[AgentRoute]:
        """旧规则：群绑定兜底链在前，默认模型兜底在最后（不重复）。"""
        chain = self.bindings.get((group_id or "").strip(), ())
        if not chain and self.active:
            chain = (self.active,)
        routes: list[AgentRoute] = []
        for profile in chain:
            route = self._route_of(profile)
            if route is None or any(item.profile == route.profile for item in routes):
                continue
            routes.append(route)
        if not routes or routes[-1].profile:
            routes.append(self.default_route)
        return routes

    def chain_for_group(self, group_id: str) -> list[AgentRoute]:
        """群的候选链：按角色预设解析，找不到配置时回落旧绑定链。"""
        if self.profiles is not None:
            return self.plan_for("group", group_id).routes
        return self._legacy_chain_for_group(group_id)

    def chain_for_direct(self, user_id: str) -> list[AgentRoute]:
        """私聊用户的候选链：同样走角色预设解析。"""
        if self.profiles is not None:
            return self.plan_for("direct", user_id).routes
        return [self.default_route]

    def for_group(self, group_id: str) -> AgentRoute:
        """群的首选路由；未绑定或绑定失效时就是默认。"""
        return self.chain_for_group(group_id)[0]

    def resolve(self, channel: str, channel_id: str = "") -> AgentRoute:
        """按渠道解析：群聊与私聊都走自己的角色预设，不绕过预设直落默认。"""
        if self.profiles is not None:
            return self.plan_for(channel, channel_id).routes[0]
        if channel != "group":
            return self.default_route
        return self.for_group(channel_id)

    def for_role(self, role: str) -> AgentRoute:
        """角色对应的路由；没配或配的套不存在时退回默认。

        角色是进程级的（预筛、表情打标、风格学习），不按群区分——它们不面对用户，
        一个进程里跑同一套就够。
        """
        route = self._route_of(self.roles.get(role, ""))
        return route or self.default_route

    def join_prefilter_llm(self, group_id: str) -> LLMClient | None:
        """群的接话预筛客户端；仅群聊使用，找不到时回落默认模型。"""
        if self.profiles is None or not (group_id or "").strip():
            return None
        pid = self.profiles.join_prefilter_for(group_id)
        if pid:
            client = self.llm_clients.get(pid)
            if client is not None:
                return client
            agent = self.agents.get(pid)
            if agent is not None:
                return agent.llm
        return self.default.llm

    def quota_status(self, channel: str, scope_id: str) -> dict[str, Any]:
        """给控制台展示的配额与当前生效模型快照。"""
        eff = self.profiles.effective_preset(channel, scope_id) if self.profiles is not None else None
        enabled = bool(eff.downgrade.enabled) if eff is not None else False
        model = eff.downgrade.model if eff is not None else ""
        max_turns = eff.downgrade.max_turns if eff is not None else 0
        plan = self.plan_for(channel, scope_id)
        if self.quota is not None:
            status = self.quota.status(
                channel,
                scope_id,
                enabled=enabled,
                model=model,
                max_turns=max_turns,
            )
            used, day = status.used, status.day
        else:
            used, day = plan.used, ""
        route = plan.routes[0]
        model_name = ""
        if model:
            profile = self.profiles.find(model) if self.profiles is not None else None
            model_name = self.names.get(model) or (profile.name if profile is not None else "") or model
        return {
            "used": used,
            "max_turns": max_turns,
            "enabled": enabled,
            "downgraded": plan.downgraded,
            "day": day,
            "model": model,
            "model_name": model_name,
            "preset_id": plan.preset_id,
            "preset_name": plan.preset_name,
            "active_model": route.profile,
            "active_model_name": route.name,
        }

    def all_agents(self) -> list[Agent]:
        """全部副本（含默认），用于资源释放。"""
        return [self.default, *self.agents.values()]


__all__ = ["AgentPool", "AgentRoute", "ChatRoutePlan"]
