"""私聊管理的端到端约束：目录、私聊覆盖、聊天记录、会话、配额与网关隔离。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from stellar.config import (
    BehaviorConfig,
    BotConfig,
    MemoryConfig,
    ReplyConfig,
    Secrets,
    Settings,
    TTSConfig,
    check_config,
    overridable_fields,
    overridable_sections,
)
from stellar.config.directusers import DirectRegistry, DirectRegistryError, direct_users_path
from stellar.config.groupconfig import (
    DirectConfigStore,
    GroupConfigConflictError,
    GroupConfigError,
)
from stellar.config.models import DirectConfig
from stellar.conversation.memory import SessionMemory
from stellar.conversation.pipeline import Pipeline, SessionGate
from stellar.conversation.reply import ListReplyChannel
from stellar.conversation.tickets import ButtonTicketStore
from stellar.core.accounts import AccountGroupMap
from stellar.core.chatlog import ROLE_USER, ChatLog
from stellar.core.quota import ChatQuotaTracker
from stellar.webui import server as console
from tests.conftest import FakeClock, make_ctx

DIRECT_SECTIONS = {
    "bot",
    "agent",
    "memory",
    "concurrency",
    "reply",
    "images",
    "media",
    "tts",
    "web",
    "video",
}

_CONFIG = """\
secrets:
  qq_appid: "102000001"
  qq_client_secret: "secret-value"

profiles:
  items:
    - id: main
      name: 主力
      llm: {provider: openai, api_key: sk-main, model: main-model}
    - id: alt
      name: 备用
      llm: {provider: openai, api_key: sk-alt, model: alt-model}
  role_presets:
    - id: default
      name: 默认角色预设
      roles: {chat: main}
    - id: alt-preset
      name: 备用预设
      roles: {chat: alt}
      downgrade: {enabled: true, model: alt, max_turns: 2}
  direct_default_preset: default
  direct_bindings:
    - {user: u1, preset: alt-preset}

mcp:
  servers:
    - {name: amiya, url: "http://127.0.0.1:9000/mcp"}

direct:
  enabled: true
  access_mode: allowlist
  record_chat: true
"""


# ---------------------------------------------------------------------------
# DirectRegistry
# ---------------------------------------------------------------------------


def test_registry_touch_alias_and_display_name_fallback(work_dir: Path) -> None:
    now = FakeClock(100.0)
    registry = DirectRegistry(work_dir / "direct-users.json", now_fn=now)

    entry = registry.touch("u1", account_id="acctA", nickname="小明")
    assert entry.first_seen_at == 100.0 and entry.last_seen_at == 100.0
    assert entry.display_name == "小明"
    assert registry.display_name("u1") == "小明"
    assert registry.display_name("missing") == "missing"

    now.advance(5)
    entry = registry.set_meta("u1", alias="博士")
    assert entry.alias == "博士"
    assert entry.display_name == "博士"
    assert registry.display_name("u1") == "博士"

    registry.set_meta("u1", alias="")
    assert registry.display_name("u1") == "小明"
    registry.set_meta("u1", nickname="")
    assert registry.display_name("u1") == "u1"


def test_registry_access_modes_and_enabled_switch(work_dir: Path) -> None:
    registry = DirectRegistry(work_dir / "direct-users.json")
    registry.set_meta("allowed", access="allow")
    registry.set_meta("blocked", access="block")

    assert registry.is_allowed("allowed", enabled=True, access_mode="all")
    assert registry.is_allowed("someone", enabled=True, access_mode="all")
    assert not registry.is_allowed("blocked", enabled=True, access_mode="all")
    assert registry.is_allowed("allowed", enabled=True, access_mode="allowlist")
    assert not registry.is_allowed("someone", enabled=True, access_mode="allowlist")
    assert not registry.is_allowed("blocked", enabled=True, access_mode="allowlist")
    assert not registry.is_allowed("allowed", enabled=False, access_mode="all")

    with pytest.raises(DirectRegistryError):
        registry.set_meta("u1", access="mute")
    with pytest.raises(DirectRegistryError):
        registry.touch("   ")


def test_registry_multi_account_filter_and_delete(work_dir: Path) -> None:
    path = direct_users_path(work_dir / "ambient")
    registry = DirectRegistry(path)
    registry.touch("u1", account_id="a", nickname="甲")
    registry.touch("u2", account_id="b", nickname="乙")
    registry.touch("u3", account_id="a", nickname="丙")

    assert {item.user_id for item in registry.list_users(account_id="a")} == {"u1", "u3"}
    assert [item.user_id for item in registry.list_users(account_id="b")] == ["u2"]
    assert {item.user_id for item in registry.list_users()} == {"u1", "u2", "u3"}

    assert registry.delete("u1") is True
    assert registry.delete("u1") is False
    reloaded = DirectRegistry(path)
    assert reloaded.get("u1") is None
    assert reloaded.get("u2").display_name == "乙"
    assert path.stat().st_mode & 0o777 == 0o600


# ---------------------------------------------------------------------------
# DirectConfigStore
# ---------------------------------------------------------------------------


def test_direct_config_store_allows_ten_sections_and_rejects_group_only(work_dir: Path) -> None:
    default = BehaviorConfig()
    store = DirectConfigStore(work_dir / "direct-config", default)
    assert set(overridable_sections("direct")) == DIRECT_SECTIONS
    assert "proactive_followups" not in overridable_fields("reply", scope="direct")

    override = store.patch_user(
        "u1",
        set_sections={
            "bot": {"prefix": "/"},
            "agent": {"max_tool_rounds": 2},
            "memory": {"max_turns": 4},
            "concurrency": {"queue_wait_s": 5.0},
            "reply": {"max_chars": 900},
            "images": {"enabled": False},
            "media": {"prefetch_images": False},
            "tts": {"enabled": False},
            "web": {"enabled": False},
            "video": {"enabled": False},
        },
    )
    assert set(override.sections) == DIRECT_SECTIONS
    assert override.version == 1
    assert store.resolve("u1").reply.max_chars == 900
    assert list(store.list_users()) == ["u1"]

    for section in ("ambient", "style", "groupkb", "stickers"):
        with pytest.raises(GroupConfigError):
            store.patch_user("u1", set_sections={section: {"enabled": False}})
    with pytest.raises(GroupConfigError):
        store.patch_user("u1", set_sections={"reply": {"proactive_followups": False}})

    with pytest.raises(GroupConfigConflictError) as conflict:
        store.patch_user("u1", set_sections={"reply": {"max_chars": 800}}, expected_version=99)
    assert conflict.value.actual == 1
    updated = store.patch_user("u1", delete_fields={"reply": ["max_chars"]}, expected_version=1)
    assert updated.version == 2
    assert "max_chars" not in updated.sections.get("reply", {})
    assert store.clear("u1") is True
    assert store.get("u1") == {}


# ---------------------------------------------------------------------------
# ChatLog
# ---------------------------------------------------------------------------


def test_chatlog_direct_channel_isolated_and_persisted(work_dir: Path) -> None:
    path = work_dir / "chat.jsonl"
    log = ChatLog(capacity=10, path=path)
    log.append("same", ROLE_USER, text="群消息", user_id="g-user", channel="group")
    log.append("same", ROLE_USER, text="私聊消息", user_id="direct-user", channel="direct")
    log.close()

    assert log.count("same") == 1
    assert log.count("same", channel="direct") == 1
    assert log.groups() == ["same"]
    assert log.directs() == ["same"]
    direct_items, _ = log.history("same", channel="direct")
    assert [item["text"] for item in direct_items] == ["私聊消息"]
    assert direct_items[0]["channel"] == "direct"

    reloaded = ChatLog(capacity=10, path=path)
    assert reloaded.count("same", channel="group") == 1
    assert reloaded.count("same", channel="direct") == 1
    assert reloaded.clear("same", channel="direct") == 1
    assert reloaded.count("same", channel="direct") == 0
    assert reloaded.count("same", channel="group") == 1


def test_chatlog_reads_legacy_lines_without_channel(work_dir: Path) -> None:
    path = work_dir / "legacy.jsonl"
    lines = [
        {"seq": 1, "ts": 1.0, "group": "old-group", "role": "user", "text": "旧消息"},
        {"seq": 2, "ts": 2.0, "group": "u1", "role": "user", "text": "私聊", "channel": "direct"},
    ]
    path.write_text("\n".join(json.dumps(item, ensure_ascii=False) for item in lines) + "\n", encoding="utf-8")

    log = ChatLog(capacity=10, path=path)

    items, _ = log.history("old-group")
    assert [item["text"] for item in items] == ["旧消息"]
    assert items[0]["channel"] == "group"
    assert log.count("old-group", channel="direct") == 0
    assert log.count("u1", channel="direct") == 1


# ---------------------------------------------------------------------------
# SessionMemory
# ---------------------------------------------------------------------------


def test_session_memory_direct_override_and_inspect() -> None:
    clock = FakeClock(1000.0)
    base = MemoryConfig(max_turns=10, max_chars_per_message=100, idle_ttl_s=1000.0)
    direct_cfg = MemoryConfig(max_turns=2, max_chars_per_message=5, idle_ttl_s=100.0)
    memory = SessionMemory(base, clock=clock, direct_cfg_of=lambda uid: direct_cfg if uid == "u1" else base)

    memory.append("direct:u1", "abcdefgh", "xyz")
    state = memory.inspect("direct:u1")
    assert state["max_turns"] == 2
    assert state["idle_ttl_s"] == 100.0
    assert state["turn_count"] == 1 and state["message_count"] == 2
    assert state["chars"] == len("abcdefgh") + len("xyz")
    assert state["ttl_remaining_s"] == pytest.approx(100.0)

    snapshot = memory.snapshot("direct:u1")
    assert snapshot[0].content.startswith("abc")
    assert snapshot[0].content.endswith("gh")
    assert len(snapshot[0].content) > 5

    other = memory.inspect("direct:u2")
    assert other["max_turns"] == 10

    clock.advance(60)
    assert memory.inspect("direct:u1")["ttl_remaining_s"] == pytest.approx(40.0)
    memory.append("direct:u1", "a", "b")
    memory.append("direct:u1", "c", "d")
    assert memory.inspect("direct:u1")["turn_count"] == 2

    clock.advance(101)
    expired = memory.inspect("direct:u1")
    assert expired["turn_count"] == 0 and expired["turns"] == []
    assert expired["max_turns"] == 2


# ---------------------------------------------------------------------------
# Pipeline TTS
# ---------------------------------------------------------------------------


class _StubAgent:
    def __init__(self, answer: str = "回答\n[[语音]]") -> None:
        self.answer = answer
        self.calls: list[Any] = []

    async def run(self, **kwargs: Any) -> Any:
        from stellar.agent.agent import AgentResult

        self.calls.append(kwargs)
        return AgentResult(text=self.answer)


class _FakeTTS:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def synthesize(self, text: str, *, params: Any = None) -> bytes:
        self.calls.append(text)
        return b"RIFF-test"


def _direct_pipeline(behavior: BehaviorConfig, store: DirectConfigStore) -> tuple[Pipeline, ListReplyChannel, _FakeTTS]:
    channel = ListReplyChannel()
    tts = _FakeTTS()
    pipeline = Pipeline(
        agent=_StubAgent(),  # type: ignore[arg-type]
        memory=SessionMemory(MemoryConfig()),
        gate=SessionGate(),
        channel=channel,
        reply_cfg=ReplyConfig(chunk_interval_s=0.0),
        bot_cfg=BotConfig(),
        direct_config=store,
        tts=tts,  # type: ignore[arg-type]
        tts_cfg=behavior.tts,
    )
    return pipeline, channel, tts


async def test_pipeline_direct_tts_respects_global_and_user_override(work_dir: Path) -> None:
    behavior = BehaviorConfig(tts=TTSConfig(enabled=False, api_key="sk-tts"))
    store = DirectConfigStore(work_dir / "direct-config", behavior)
    store.patch_user("u1", set_sections={"tts": {"enabled": True}})
    pipeline, channel, tts = _direct_pipeline(behavior, store)

    await pipeline.handle(make_ctx(text="说话", channel="direct", user_id="u2", channel_id=""))
    assert tts.calls == []
    assert channel.voices == []
    assert channel.sent == ["回答"]

    await pipeline.handle(make_ctx(text="说话", channel="direct", user_id="u1", channel_id=""))
    assert len(tts.calls) == 1
    assert len(channel.voices) == 1

    # 全局开启、单个用户关掉：只有没覆盖的用户走语音
    behavior.tts.enabled = True
    store.patch_user("u1", set_sections={"tts": {"enabled": False}})
    pipeline2, channel2, tts2 = _direct_pipeline(behavior, store)
    await pipeline2.handle(make_ctx(text="说话", channel="direct", user_id="u1", channel_id=""))
    assert tts2.calls == [] and channel2.voices == []
    await pipeline2.handle(make_ctx(text="说话", channel="direct", user_id="u2", channel_id=""))
    assert len(tts2.calls) == 1 and len(channel2.voices) == 1


# ---------------------------------------------------------------------------
# Gateway
# ---------------------------------------------------------------------------


def _fake_direct(user_id: str, text: str = "私聊", message_id: str = "m1") -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        user_id=user_id,
        nickname="甲",
        channel_id="",
        is_direct=True,
        is_at=False,
        guild_id="",
        message_id=message_id,
        is_self=False,
        message=None,
        at_target=[],
        reference_message_id="",
        is_admin=False,
        attachments=[],
    )


class _StubPipeline:
    def __init__(self) -> None:
        self.seen: list[Any] = []

    async def handle(self, ctx: Any) -> None:
        self.seen.append(ctx)


async def _dispatch(gateway: Any, data: Any) -> bool:
    item = gateway.bot.message_handlers[0]
    if not await item.custom_verify(data):
        return False
    await item.function(data)
    return True


@pytest.fixture
def _gateway_deps() -> Any:
    pytest.importorskip("amiyabot", reason="网关用例需要 amiyabot")
    from stellar.gateway import QQBotGateway

    return QQBotGateway


def _gateway_settings(enabled: bool = True, access_mode: str = "all", record_chat: bool = True) -> Settings:
    return Settings(
        secrets=Secrets(qq_appid="102000001", qq_client_secret="secret"),
        behavior=BehaviorConfig(
            direct=DirectConfig(enabled=enabled, access_mode=access_mode, record_chat=record_chat),
            bot=BotConfig(loop_guard_limit=4),
        ),
    )


async def test_gateway_direct_access_gate_drops_silently(work_dir: Path, _gateway_deps: Any) -> None:
    registry = DirectRegistry(work_dir / "direct-users.json")
    registry.set_meta("allowed", access="allow")
    registry.set_meta("blocked", access="block")
    pipeline = _StubPipeline()
    gateway = _gateway_deps.build(
        _gateway_settings(access_mode="allowlist"),
        pipeline,  # type: ignore[arg-type]
        direct_registry=registry,
    )

    await _dispatch(gateway, _fake_direct("allowed", "在吗", "m1"))
    await _dispatch(gateway, _fake_direct("blocked", "在吗", "m2"))
    await _dispatch(gateway, _fake_direct("stranger", "在吗", "m3"))
    assert [ctx.user_id for ctx in pipeline.seen] == ["allowed"], "非白名单与黑名单都必须静默丢弃"
    assert registry.get("allowed") is not None
    assert registry.get("stranger") is not None, "被拒用户也应记进目录"

    pipeline2 = _StubPipeline()
    disabled = _gateway_deps.build(
        _gateway_settings(enabled=False, access_mode="all"),
        pipeline2,  # type: ignore[arg-type]
        direct_registry=registry,
    )
    await _dispatch(disabled, _fake_direct("allowed", "在吗", "m4"))
    assert pipeline2.seen == []


async def test_gateway_direct_loop_guard_and_no_group_leak(work_dir: Path, _gateway_deps: Any) -> None:
    registry = DirectRegistry(work_dir / "direct-users.json")
    registry.set_meta("u1", access="allow")
    registry.set_meta("u2", access="allow")
    pipeline = _StubPipeline()
    group_map = AccountGroupMap()
    watcher = SimpleNamespace(observe=lambda *a, **k: None, remember=lambda *a, **k: None)
    observed: list[Any] = []
    remembered: list[Any] = []
    watcher.observe = lambda *a, **k: observed.append((a, k))
    watcher.remember = lambda *a, **k: remembered.append((a, k))
    log = ChatLog(capacity=20)
    gateway = _gateway_deps.build(
        _gateway_settings(access_mode="allowlist"),
        pipeline,  # type: ignore[arg-type]
        direct_registry=registry,
        group_map=group_map,
        watcher=watcher,
        chatlog=log,
    )

    for index in range(3):
        assert await _dispatch(gateway, _fake_direct("u1", f"问{index}", f"m{index}"))
    assert await _dispatch(gateway, _fake_direct("u1", "第四问", "m4")) is False, "同一人连续私聊应触发熔断"
    assert await _dispatch(gateway, _fake_direct("u2", "换人问", "m5")) is True

    assert len(pipeline.seen) == 4
    assert group_map.snapshot() == {}
    assert observed == [] and remembered == [], "私聊不能进入群旁听 watcher"
    assert log.groups() == []
    assert log.directs() == ["u1", "u2"]
    items, _ = log.history("u1", channel="direct")
    assert [item["text"] for item in items] == ["问0", "问1", "问2"]


async def test_gateway_direct_record_chat_can_be_disabled(work_dir: Path, _gateway_deps: Any) -> None:
    registry = DirectRegistry(work_dir / "direct-users.json")
    pipeline = _StubPipeline()
    log = ChatLog(capacity=20)
    gateway = _gateway_deps.build(
        _gateway_settings(record_chat=False),
        pipeline,  # type: ignore[arg-type]
        direct_registry=registry,
        chatlog=log,
    )
    await _dispatch(gateway, _fake_direct("u1", "别记我", "m1"))
    assert len(pipeline.seen) == 1
    assert log.directs() == []


# ---------------------------------------------------------------------------
# WebUI 单聊接口
# ---------------------------------------------------------------------------


def _state(work_dir: Path) -> console._State:
    path = work_dir / "config.yaml"
    path.write_text(_CONFIG, encoding="utf-8")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    settings = check_config(raw, quiet=True)[2]
    assert settings is not None
    state = console._State(config_path=path, settings=settings, started_at=0.0)
    state.direct_registry = DirectRegistry(work_dir / "direct-users.json")
    state.direct_config = DirectConfigStore(work_dir / "direct-config", settings.behavior)
    state.chatlog = ChatLog(capacity=50)
    state.memory = SessionMemory(MemoryConfig())
    state.tickets = ButtonTicketStore(ReplyConfig())
    state.quota = ChatQuotaTracker()
    return state


def test_directs_view_and_detail(work_dir: Path) -> None:
    state = _state(work_dir)
    state.direct_registry.touch("u1", account_id="102000001", nickname="小明")
    state.direct_registry.set_meta("u1", alias="博士", access="allow")
    state.quota.record("direct", "u1", 2)

    view = state.directs_view()
    assert view["ok"] is True
    assert view["editable"] is True
    assert view["direct_default_preset"] == "default"
    assert {item["id"] for item in view["presets"]} == {"default", "alt-preset"}
    assert {section["id"] for section in view["sections"]} == DIRECT_SECTIONS
    reply_fields = next(item for item in view["sections"] if item["id"] == "reply")["fields"]
    assert "proactive_followups" not in {field["key"] for field in reply_fields}
    assert view["direct"]["values"] == {
        "enabled": True,
        "access_mode": "allowlist",
        "record_chat": True,
    }
    user = next(item for item in view["users"] if item["id"] == "u1")
    assert user["display_name"] == "博士"
    assert user["preset"] == "alt-preset"
    assert user["preset_name"] == "备用预设"
    assert user["quota"]["used"] == 2
    assert user["quota"]["downgraded"] is True

    status, detail = state.direct_detail("u1")
    assert status == 200 and detail["ok"] is True
    assert detail["preset"] == "alt-preset"
    assert detail["effective_preset_info"]["id"] == "alt-preset"
    assert detail["effective_preset_info"]["roles"]["chat"] == "alt"
    assert detail["effective_preset_info"]["downgrade"]["enabled"] is True
    assert detail["version"] == 0
    assert detail["section_overrides"] == {}
    assert "reply" in detail["effective_sections"]
    assert "proactive_followups" not in detail["effective_sections"]["reply"]
    assert {section["id"] for section in detail["direct_sections"]} == DIRECT_SECTIONS
    assert state.direct_detail("")[0] == 400


def test_directs_config_meta_and_conflicts(work_dir: Path) -> None:
    state = _state(work_dir)

    status, body = state.save_direct_meta({"user": "u1", "alias": "博士", "access": "allow"})
    assert status == 200 and body["meta"]["alias"] == "博士"
    assert state.save_direct_meta({"user": "u1", "access": "mute"})[0] == 422
    assert state.save_direct_meta({"user": ""})[0] == 400

    status, body = state.save_direct_config(
        {"user": "u1", "set": {"reply": {"max_chars": 900}, "tts": {"enabled": False}}}
    )
    assert status == 200 and body["version"] == 1
    assert set(body["section_overrides"]) == {"reply", "tts"}

    status, conflict = state.save_direct_config(
        {"user": "u1", "set": {"reply": {"max_chars": 800}}, "version": 0}
    )
    assert status == 409 and conflict["code"] == "conflict"
    assert conflict["expected_version"] == 0 and conflict["actual_version"] == 1

    assert state.save_direct_config({"user": "u1", "set": {"ambient": {"enabled": False}}})[0] == 422
    assert (
        state.save_direct_config({"user": "u1", "set": {"reply": {"proactive_followups": False}}})[0]
        == 422
    )

    status, body = state.save_direct_config(
        {"user": "u1", "delete": {"reply": ["max_chars"]}, "version": 1}
    )
    assert status == 200 and body["version"] == 2
    assert "reply" not in body["section_overrides"]


def test_directs_chat_session_and_quota(work_dir: Path) -> None:
    state = _state(work_dir)
    state.chatlog.append("u1", ROLE_USER, text="私聊记录", user_id="u1", channel="direct")
    state.chatlog.append("u1", ROLE_USER, text="群记录", user_id="u1", channel="group")

    status, chat = state.direct_chat("u1")
    assert status == 200 and chat["total"] == 1
    assert [item["text"] for item in chat["messages"]] == ["私聊记录"]
    assert state.direct_chat("")[0] == 400

    status, cleared = state.clear_direct_chat({"user": "u1"})
    assert status == 200 and cleared["removed"] == 1
    assert state.chatlog.count("u1", channel="group") == 1
    assert state.clear_direct_chat({"user": ""})[0] == 400

    state.memory.append("direct:u1", "你好", "在的")
    session = state.direct_session("u1")
    assert session["available"] is True
    assert session["session"]["turn_count"] == 1
    status, reset = state.reset_direct_session({"user": "u1"})
    assert status == 200 and reset["cleared"] is True
    assert state.memory.snapshot("direct:u1") == []
    assert state.reset_direct_session({"user": ""})[0] == 400

    state.quota.record("direct", "u1", 2)
    assert state.directs_view()["users"][0]["quota"]["used"] == 2


def test_directs_delete_cleans_everything(work_dir: Path) -> None:
    state = _state(work_dir)
    state.direct_registry.touch("u1", account_id="102000001", nickname="小明")
    state.save_direct_config({"user": "u1", "set": {"reply": {"max_chars": 900}}})
    state.chatlog.append("u1", ROLE_USER, text="私聊", user_id="u1", channel="direct")
    state.memory.append("direct:u1", "你好", "在的")
    state.quota.record("direct", "u1", 1)

    status, body = state.delete_direct({"user": "u1"})

    assert status == 200 and body["ok"] is True
    assert body["unbound"] is True
    assert body["cleared_overrides"] is True
    assert body["cleared_chat"] == 1
    assert body["quota_reset"] == 1
    assert body["removed_meta"] is True
    assert state.direct_registry.get("u1") is None
    assert state.direct_config.override_sections("u1") == {}
    assert state.chatlog.count("u1", channel="direct") == 0
    assert state.memory.snapshot("direct:u1") == []
    saved = yaml.safe_load(state.config_path.read_text(encoding="utf-8"))
    assert saved["profiles"]["direct_bindings"] == []
    assert state.quota.count("direct", "u1") == 0
    assert state.delete_direct({"user": ""})[0] == 400


def test_profiles_save_rejects_deleting_default_preset(work_dir: Path) -> None:
    state = _state(work_dir)
    before = state.config_path.read_text(encoding="utf-8")

    status, body = state.save_profiles(
        {
            "models": [{"id": "main", "name": "主力", "llm": {"model": "m", "api_key": "sk"}}],
            "role_presets": [{"id": "alt-preset", "roles": {"chat": "main"}}],
            "bindings": [],
        }
    )

    assert status == 422 and body["ok"] is False
    assert body["issues"][0]["path"] == "profiles.role_presets"
    assert "默认角色预设" in body["issues"][0]["message"]
    assert state.config_path.read_text(encoding="utf-8") == before
