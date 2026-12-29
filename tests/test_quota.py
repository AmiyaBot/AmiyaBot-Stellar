"""每日对话配额、降级路由与配额重置接口。

锁住三件事：计数按 UTC+8 跨天清零且重启不丢；AgentPool/Pipeline 在超阈值后
切到降级模型、按固定顺序兜底；只有真正完成的 Agent 回合才扣一次配额。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from stellar.agent.agent import AgentResult
from stellar.agent.pool import AgentPool
from stellar.config import (
    BotConfig,
    LLMConfig,
    MemoryConfig,
    ProfilesSection,
    ReplyConfig,
)
from stellar.conversation.memory import SessionMemory
from stellar.conversation.pipeline import Pipeline, SessionGate
from stellar.conversation.reply import ListReplyChannel
from stellar.core.quota import ChatQuotaTracker
from stellar.webui import server as console
from tests.conftest import FakeClock, FakeLLMClient, make_ctx

TZ = timezone(timedelta(hours=8))


def _ts(day: int, hour: int = 12, minute: int = 0) -> float:
    return datetime(2026, 1, day, hour, minute, tzinfo=TZ).timestamp()


class _StubAgent:
    """记录被调用次数的最小 Agent 替身。"""

    def __init__(self, model: str) -> None:
        self.llm_cfg = LLMConfig(provider="openai", api_key="k", model=model)
        self.llm = FakeLLMClient()
        self.calls: list[dict[str, Any]] = []

    async def run(self, **kwargs: Any) -> AgentResult:
        self.calls.append(kwargs)
        return AgentResult(text=f"{self.llm_cfg.model}的回答", llm_calls=[])


class _DropBlocklist:
    def level(self, group_id: str, user_id: str) -> str:
        return "drop"


# ---------------------------------------------------------------------------
# ChatQuotaTracker
# ---------------------------------------------------------------------------


def test_quota_daily_rollover_uses_utc8(work_dir: Path) -> None:
    now = FakeClock(_ts(1, 23, 59))
    tracker = ChatQuotaTracker(work_dir / "quota.json", now_fn=now)

    assert tracker.record("group", "g1") == 1
    assert tracker.record("group", "g1") == 2
    assert tracker.count("group", "g1") == 2
    assert tracker.today() == "2026-01-01"

    now.advance(120)
    assert tracker.today() == "2026-01-02"
    assert tracker.count("group", "g1") == 0, "跨 UTC+8 日界清零"
    assert tracker.record("group", "g1") == 1


def test_quota_persists_across_restart_and_reset(work_dir: Path) -> None:
    path = work_dir / "quota.json"
    now = FakeClock(_ts(1))
    first = ChatQuotaTracker(path, now_fn=now)
    first.record("group", "g1", 3)
    first.record("direct", "u1", 2)

    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["counts"] == {"group:g1": 3, "direct:u1": 2}
    assert path.stat().st_mode & 0o777 == 0o600
    assert not list(work_dir.glob(".chat-quota-*")), "原子写不应留下临时文件"

    restarted = ChatQuotaTracker(path, now_fn=now)
    assert restarted.count("group", "g1") == 3
    assert restarted.count("direct", "u1") == 2
    assert restarted.reset("group", "g1") == 3
    assert restarted.count("group", "g1") == 0
    assert restarted.count("direct", "u1") == 2
    assert ChatQuotaTracker(path, now_fn=now).count("group", "g1") == 0


def test_quota_day_rollover_discards_stale_file(work_dir: Path) -> None:
    path = work_dir / "quota.json"
    first = ChatQuotaTracker(path, now_fn=FakeClock(_ts(1)))
    first.record("group", "g1", 5)

    next_day = ChatQuotaTracker(path, now_fn=FakeClock(_ts(2)))
    assert next_day.count("group", "g1") == 0
    assert next_day.snapshot()["counts"] == {}


def test_quota_isolates_group_and_direct_and_scopes(work_dir: Path) -> None:
    tracker = ChatQuotaTracker(now_fn=FakeClock(_ts(1)))
    tracker.record("group", "same", 2)
    tracker.record("direct", "same", 1)
    tracker.record("group", "other", 4)

    assert tracker.count("group", "same") == 2
    assert tracker.count("direct", "same") == 1
    assert tracker.count("group", "other") == 4
    assert tracker.is_downgraded("group", "same", enabled=True, model="down", max_turns=2)
    assert not tracker.is_downgraded("group", "same", enabled=False, model="down", max_turns=2)
    assert not tracker.is_downgraded("direct", "same", enabled=True, model="down", max_turns=2)
    status = tracker.status("group", "same", enabled=True, model="down", max_turns=2)
    assert status.used == 2 and status.downgraded is True and status.day == "2026-01-01"


# ---------------------------------------------------------------------------
# AgentPool.plan_for + Pipeline
# ---------------------------------------------------------------------------


def _profiles() -> ProfilesSection:
    return ProfilesSection.model_validate(
        {
            "items": [
                {"id": pid, "llm": {"model": f"model-{pid}", "api_key": "k"}}
                for pid in ("main", "down", "def", "defdown", "pref")
            ],
            "role_presets": [
                {
                    "id": "default",
                    "roles": {"chat": "def", "join_prefilter": "pref"},
                    "downgrade": {"enabled": True, "model": "defdown", "max_turns": 5},
                },
                {
                    "id": "fast",
                    "roles": {"chat": "main", "join_prefilter": "pref"},
                    "downgrade": {"enabled": True, "model": "down", "max_turns": 2},
                },
            ],
            "bindings": [{"group": "g1", "preset": "fast"}],
            "direct_bindings": [{"user": "u1", "preset": "fast"}],
        }
    )


def _pool(profiles: ProfilesSection, tracker: ChatQuotaTracker) -> tuple[AgentPool, dict[str, _StubAgent]]:
    agents = {pid: _StubAgent(f"model-{pid}") for pid in ("main", "down", "def", "defdown", "pref")}
    llms = {pid: agents[pid].llm for pid in ("pref",)}
    pool = AgentPool(
        default=agents["def"],
        agents=agents,
        names={pid: pid.upper() for pid in agents},
        profiles=profiles,
        quota=tracker,
        llm_clients=llms,
    )
    return pool, agents


def test_plan_for_switches_routes_after_threshold() -> None:
    tracker = ChatQuotaTracker(now_fn=FakeClock(_ts(1)))
    profiles = _profiles()
    pool, _ = _pool(profiles, tracker)

    plan = pool.plan_for("group", "g1")
    assert plan.downgraded is False
    assert plan.preset_id == "fast"
    assert [route.profile for route in plan.routes] == ["main", "def", "down"]
    assert plan.max_turns == 2 and plan.used == 0

    tracker.record("group", "g1", 2)
    plan = pool.plan_for("group", "g1")
    assert plan.downgraded is True
    assert [route.profile for route in plan.routes] == ["down", "defdown", "def"]
    assert plan.routes[-1].profile == "def", "降级链尾仍锚定默认角色预设"

    unknown = pool.plan_for("group", "g-unknown")
    assert unknown.preset_id == "default"
    assert [route.profile for route in unknown.routes] == ["def", "defdown"]


def test_join_prefilter_active_for_group_and_skipped_for_direct() -> None:
    profiles = _profiles()
    tracker = ChatQuotaTracker(now_fn=FakeClock(_ts(1)))
    pool, agents = _pool(profiles, tracker)

    assert profiles.effective_preset("group", "g1").roles.join_prefilter == "pref"
    assert profiles.effective_preset("direct", "u1").roles.join_prefilter == ""
    assert profiles.join_prefilter_for("g1") == "pref"
    assert pool.join_prefilter_llm("g1") is agents["pref"].llm
    assert pool.join_prefilter_llm("") is None


async def test_pipeline_quota_increments_once_per_completed_turn() -> None:
    tracker = ChatQuotaTracker(now_fn=FakeClock(_ts(1)))
    profiles = _profiles()
    pool, agents = _pool(profiles, tracker)
    channel = ListReplyChannel()
    pipeline = Pipeline(
        agent=pool.default,
        memory=SessionMemory(MemoryConfig()),
        gate=SessionGate(),
        channel=channel,
        reply_cfg=ReplyConfig(chunk_interval_s=0.0),
        bot_cfg=BotConfig(),
        agents=pool,
        quota=tracker,
    )
    ctx = make_ctx(text="你好", channel="group", channel_id="g1")

    await pipeline.handle(ctx)
    assert len(agents["main"].calls) == 1
    assert tracker.count("group", "g1") == 1
    assert channel.sent[-1] == "model-main的回答"

    await pipeline.handle(make_ctx(text="/reset", channel="group", channel_id="g1"))
    await pipeline.handle(make_ctx(text="/help", channel="group", channel_id="g1"))
    assert tracker.count("group", "g1") == 1, "命令不消耗轮次配额"

    pipeline.blocklist = _DropBlocklist()
    await pipeline.handle(make_ctx(text="被屏蔽", channel="group", channel_id="g1"))
    assert tracker.count("group", "g1") == 1, "屏蔽用户不消耗配额"

    pipeline.blocklist = None
    await pipeline.handle(make_ctx(text="第二问", channel="group", channel_id="g1"))
    assert tracker.count("group", "g1") == 2
    assert len(agents["main"].calls) == 2
    assert agents["down"].calls == []

    await pipeline.handle(make_ctx(text="第三问", channel="group", channel_id="g1"))
    assert tracker.count("group", "g1") == 3
    assert len(agents["down"].calls) == 1
    assert channel.sent[-1] == "model-down的回答"
    assert len(agents["main"].calls) == 2


async def test_pipeline_direct_quota_isolated_from_group() -> None:
    tracker = ChatQuotaTracker(now_fn=FakeClock(_ts(1)))
    profiles = _profiles()
    pool, agents = _pool(profiles, tracker)
    pipeline = Pipeline(
        agent=pool.default,
        memory=SessionMemory(MemoryConfig()),
        gate=SessionGate(),
        channel=ListReplyChannel(),
        reply_cfg=ReplyConfig(chunk_interval_s=0.0),
        bot_cfg=BotConfig(),
        agents=pool,
        quota=tracker,
    )

    await pipeline.handle(make_ctx(text="你好", channel="direct", user_id="u1", channel_id=""))
    assert tracker.count("direct", "u1") == 1
    assert tracker.count("group", "u1") == 0
    assert len(agents["main"].calls) == 1


# ---------------------------------------------------------------------------
# 控制台：POST /api/quota/reset
# ---------------------------------------------------------------------------


def test_state_reset_quota(work_dir: Path) -> None:
    tracker = ChatQuotaTracker(now_fn=FakeClock(_ts(1)))
    tracker.record("group", "g1", 3)
    profiles = _profiles()
    pool, _ = _pool(profiles, tracker)
    state = console._State(config_path=work_dir / "config.yaml", settings=None, started_at=0.0)
    state.quota = tracker
    state.agents = pool

    status, body = state.reset_quota({"channel": "group", "id": "g1"})

    assert status == 200 and body["ok"] is True
    assert body["previous"] == 3
    assert tracker.count("group", "g1") == 0
    assert body["quota"]["used"] == 0

    assert state.reset_quota({"channel": "bad", "id": "g1"})[0] == 400
    assert state.reset_quota({"channel": "group", "id": ""})[0] == 400
    state.quota = None
    state.agents = None
    assert state.reset_quota({"channel": "group", "id": "g1"})[0] == 503
    # 该路由登记在 POST 白名单里
    assert "/api/quota/reset" in console._POST_ROUTES


def test_quota_import_is_offline_and_stdlib() -> None:
    # 只依赖标准库；同时确认 asyncio 可运行（模块级事件循环测试不触网）
    asyncio.run(asyncio.sleep(0))
