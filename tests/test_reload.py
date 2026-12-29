"""配置热重载：哪些改动原地生效、哪些必须重启、控制台怎么回报。

锁住三条性质：

1. 常见行为参数改完立刻生效——组件持有的是配置对象的**引用**，测试用别名验证；
2. 绑死了资源的项（QQ 凭据、配置台端口、MCP 清单、落盘目录）留在旧值上并报「需重启」，
   不能让 ``Settings`` 显示一个实际没生效的新值；
3. 保存接口的 ``restart_required`` 跟着真实结果走，不再永远是 ``True``。
"""

from __future__ import annotations

import asyncio
import copy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import yaml

from stellar.agent import Agent
from stellar.agent.pool import AgentPool
from stellar.agent.prompt import PromptBuilder
from stellar.app import make_reloader
from stellar.config import Settings, apply_hot, changed_paths, check_config
from stellar.conversation.pipeline import ConcurrencyLimiter
from stellar.integrations.composite import CompositeToolProvider
from stellar.webui import server as console
from tests.conftest import FakeLLMClient, FakeToolProvider

BASE: dict[str, Any] = {
    "secrets": {"qq_appid": "102000001", "qq_client_secret": "secret-value"},
    "llm": {"provider": "deepseek", "api_key": "sk-test", "model": "deepseek-flash"},
    "mcp": {"servers": [{"name": "amiya", "url": "http://127.0.0.1:9000/mcp"}]},
    "ambient": {"enabled": True, "cooldown_s": 600},
    "style": {"enabled": True, "dir": "data/style"},
    "concurrency": {"max_concurrent": 8, "global_wait_s": 3.0, "queue_wait_s": 30.0},
    "reply": {"max_chars": 1500},
    "logging": {"level": "INFO"},
    "webui": {"enabled": True, "host": "127.0.0.1", "port": 8787, "token": ""},
}


def _settings(overrides: dict[str, Any] | None = None) -> Settings:
    raw = copy.deepcopy(BASE)
    for section, values in (overrides or {}).items():
        block = raw.get(section)
        if isinstance(block, dict) and isinstance(values, dict):
            block.update(values)
        else:
            raw[section] = values
    missing, invalid, settings = check_config(raw, quiet=True)
    assert settings is not None, (missing, invalid)
    return settings


# ---------------------------------------------------------------------------
# 差异计算
# ---------------------------------------------------------------------------


def test_nested_field_change_is_detected() -> None:
    assert changed_paths(_settings(), _settings({"ambient": {"cooldown_s": 120}})) == ["ambient.cooldown_s"]


def test_identical_config_has_no_change() -> None:
    assert changed_paths(_settings(), _settings()) == []
    assert not apply_hot(_settings(), _settings()).changed


# ---------------------------------------------------------------------------
# 原地生效
# ---------------------------------------------------------------------------


def test_hot_field_is_visible_through_existing_reference() -> None:
    """组件持有的是 ``settings.behavior.ambient`` 这个对象本身，改字段即可见。"""
    current = _settings()
    held = current.behavior.ambient

    plan = apply_hot(current, _settings({"ambient": {"cooldown_s": 90}}))

    assert plan.hot == ("ambient.cooldown_s",)
    assert held.cooldown_s == 90
    assert not plan.restart


def test_reply_change_is_hot() -> None:
    current = _settings()
    plan = apply_hot(current, _settings({"reply": {"max_chars": 800}}))
    assert current.behavior.reply.max_chars == 800
    assert "reply.max_chars" in plan.hot


def test_sticker_config_restarts_only_when_instance_or_directory_changes() -> None:
    current = _settings()
    config = current.behavior.stickers
    fresh = _settings(
        {"stickers": {"enabled": False, "dir": "new-library", "learn_profile": "vision", "send_still": True}}
    )

    plan = apply_hot(current, fresh)

    assert [path for path, _ in plan.restart] == ["stickers.dir", "stickers.enabled"]
    assert plan.hot == ("stickers.learn_profile", "stickers.send_still")
    assert plan.rebuild == ("stickers",)
    assert config.enabled and config.dir == "data/stickers"
    assert config.learn_profile == "vision" and config.send_still


def test_log_level_is_hot() -> None:
    current = _settings()
    plan = apply_hot(current, _settings({"logging": {"level": "DEBUG"}}))
    assert current.behavior.logging.level == "DEBUG"
    assert "logging.level" in plan.hot


# ---------------------------------------------------------------------------
# 必须重启
# ---------------------------------------------------------------------------


def test_qq_credentials_keep_old_value() -> None:
    current = _settings()
    plan = apply_hot(current, _settings({"secrets": {"qq_appid": "999"}}))

    assert current.secrets.qq_appid == "102000001"
    assert [path for path, _ in plan.restart] == ["secrets.qq_appid"]
    assert "secrets.qq_appid" not in plan.hot


def test_console_port_keeps_old_value() -> None:
    current = _settings()
    plan = apply_hot(current, _settings({"webui": {"port": 9999}}))

    assert current.behavior.webui.port == 8787
    assert "webui.port" in [path for path, _ in plan.restart]


def test_mcp_servers_keep_old_value() -> None:
    current = _settings()
    fresh = _settings({"mcp": {"servers": [{"name": "amiya", "url": "http://127.0.0.1:9100/mcp"}]}})
    plan = apply_hot(current, fresh)

    assert current.behavior.mcp.servers[0].url == "http://127.0.0.1:9000/mcp"
    assert "mcp.servers" in [path for path, _ in plan.restart]


def test_storage_dir_keeps_old_value() -> None:
    """样式目录绑给了 store 实例，改了也不会写过去——报需重启而不是假装生效。"""
    current = _settings()
    plan = apply_hot(current, _settings({"style": {"dir": "data/style2"}}))

    assert current.behavior.style.dir == "data/style"
    assert "style.dir" in [path for path, _ in plan.restart]


def test_media_section_keeps_old_value() -> None:
    """媒体回调服务与下载选项一起装进框架，整段都要重启。"""
    current = _settings()
    plan = apply_hot(current, _settings({"media": {"download_images": False}}))

    assert current.behavior.media.download_images is True
    assert "media.download_images" in [path for path, _ in plan.restart]


def test_image_client_fields_keep_old_value() -> None:
    """连接池参数只在装配时起作用，报「需重启」比显示新值诚实。"""
    current = _settings()
    plan = apply_hot(current, _settings({"images": {"timeout_s": 3.0}}))

    assert current.behavior.images.timeout_s == 10.0
    assert "images.timeout_s" in [path for path, _ in plan.restart]


def test_restart_items_group_by_reason() -> None:
    current = _settings()
    fresh = _settings({"secrets": {"qq_appid": "9"}, "webui": {"port": 9999}})
    items = apply_hot(current, fresh).restart_items()

    assert len(items) == 2
    assert all({"reason", "fields"} <= set(item) for item in items)


# ---------------------------------------------------------------------------
# 需要重建组件的字段：值先写入，由装配根重建
# ---------------------------------------------------------------------------


def test_llm_change_applies_and_requests_rebuild() -> None:
    current = _settings()
    plan = apply_hot(current, _settings({"llm": {"model": "deepseek-pro"}}))

    assert current.behavior.llm.model == "deepseek-pro"
    assert plan.rebuild == ("profiles",)


def test_profiles_change_requests_rebuild() -> None:
    current = _settings()
    fresh = _settings(
        {
            "profiles": {
                "items": [
                    {
                        "id": "p1",
                        "name": "贵模型",
                        "llm": {"provider": "deepseek", "api_key": "sk-pro", "model": "deepseek-pro"},
                    }
                ],
                "role_presets": [
                    {"id": "default", "name": "默认角色预设", "roles": {"chat": "p1"}},
                    {"id": "main", "name": "主力", "roles": {"chat": "p1"}},
                ],
                "group_default_preset": "main",
                "bindings": [{"group": "g1", "preset": "main"}],
            }
        }
    )
    plan = apply_hot(current, fresh)

    assert current.active_preset_name() == "主力"
    assert current.profiles.chat_profile("g1") == "p1"
    assert plan.rebuild == ("profiles",)


def test_tts_and_web_request_rebuild() -> None:
    current = _settings()
    plan = apply_hot(current, _settings({"tts": {"enabled": True, "provider": "deepseek", "api_key": "k"}}))
    assert "tts" in plan.rebuild

    plan = apply_hot(current, _settings({"web": {"enabled": True, "api_key": "sk-web"}}))
    assert "web" in plan.rebuild


def test_concurrency_change_requests_limiter_rebuild() -> None:
    current = _settings()
    plan = apply_hot(current, _settings({"concurrency": {"max_concurrent": 16}}))

    assert current.behavior.concurrency.max_concurrent == 16
    assert "limiter" in plan.rebuild


# ---------------------------------------------------------------------------
# 限流器重配置
# ---------------------------------------------------------------------------


async def test_limiter_reconfigure_takes_effect_without_stalling() -> None:
    limiter = ConcurrencyLimiter(max_concurrent=2, wait_s=0.5)
    async with limiter.enter():
        limiter.reconfigure(max_concurrent=4)
        assert limiter.limit == 4
        async with limiter.enter():
            assert limiter.active == 2
    assert limiter.active == 0


async def test_limiter_reconfigure_lowers_after_drain() -> None:
    limiter = ConcurrencyLimiter(max_concurrent=4, wait_s=0.5)
    limiter.reconfigure(max_concurrent=1)
    assert limiter.limit == 1
    async with limiter.enter():
        assert limiter.active == 1
    assert limiter.active == 0


# ---------------------------------------------------------------------------
# 控制台：保存结果里带上热重载回执
# ---------------------------------------------------------------------------

SAMPLE = """\
secrets:
  qq_appid: "102000001"
  qq_client_secret: "secret-value"

llm:
  provider: deepseek
  api_key: "sk-abcdefgh12345678"
  model: "deepseek-flash"

mcp:
  servers:
    - name: amiya
      url: "http://127.0.0.1:9000/mcp"

ambient:
  enabled: true
  cooldown_s: 600

webui:
  enabled: true
  host: 127.0.0.1
  port: 8787
  token: ""
"""


def _state(work_dir, reloader=None) -> console._State:  # 测试内部
    path = work_dir / "config.yaml"
    path.write_text(SAMPLE, encoding="utf-8")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return console._State(
        config_path=path,
        settings=check_config(raw, quiet=True)[2],
        started_at=0.0,
        reloader=reloader,
    )


def test_save_reports_hot_fields(work_dir) -> None:
    calls: list[int] = []
    state = _state(
        work_dir,
        lambda: calls.append(1)
        or {"available": True, "ok": True, "hot": ["ambient.cooldown_s"], "restart": [], "rebuilt": []},
    )

    status, body = state.save({"ambient.cooldown_s": 120}, None, False)

    assert status == 200
    assert calls == [1]
    assert body["restart_required"] is False
    assert body["reload"]["hot"] == ["ambient.cooldown_s"]


def test_save_flags_restart_when_something_is_pending(work_dir) -> None:
    state = _state(
        work_dir,
        lambda: {
            "available": True,
            "ok": True,
            "hot": [],
            "restart": [{"reason": "QQ 凭据在启动时完成握手", "fields": ["secrets.qq_appid"]}],
            "rebuilt": [],
        },
    )

    status, body = state.save({"ambient.cooldown_s": 120}, None, False)

    assert status == 200
    assert body["restart_required"] is True
    assert body["reload"]["restart"][0]["fields"] == ["secrets.qq_appid"]


def test_save_without_reloader_says_restart(work_dir) -> None:
    state = _state(work_dir)

    _status, body = state.save({"ambient.cooldown_s": 120}, None, False)

    assert body["restart_required"] is True
    assert body["reload"]["available"] is False


def test_save_survives_reloader_crash(work_dir) -> None:
    def boom() -> dict[str, Any]:
        raise RuntimeError("炸了")

    state = _state(work_dir, boom)

    status, body = state.save({"ambient.cooldown_s": 120}, None, False)

    assert status == 200
    assert body["ok"] is True
    assert body["restart_required"] is True
    assert "RuntimeError" in body["reload"]["message"]


# ---------------------------------------------------------------------------
# 全链路：控制台线程保存 → 切回事件循环 → 组件吃到新值
# ---------------------------------------------------------------------------


def _context(settings: Settings) -> SimpleNamespace:
    """只带热更路径会用到的组件（模型重建分支需要真的 Agent / AgentPool）。"""
    agent = Agent(
        llm=FakeLLMClient(),
        provider=FakeToolProvider(),
        prompt=PromptBuilder(settings.behavior),
        cfg=settings.behavior.agent,
        llm_cfg=settings.behavior.llm,
        server_timeouts={},
    )
    return SimpleNamespace(
        settings=settings,
        pipeline=SimpleNamespace(
            limiter=ConcurrencyLimiter(
                settings.behavior.concurrency.max_concurrent,
                settings.behavior.concurrency.global_wait_s,
            ),
            queue_wait_s=settings.behavior.concurrency.queue_wait_s,
            tts=None,
            voice_prob=0.0,
        ),
        provider=CompositeToolProvider(FakeToolProvider()),
        agent=agent,
        agents=AgentPool(default=agent),
        prompt=PromptBuilder(settings.behavior),
        style=SimpleNamespace(set_llm=lambda llm: None),
        groupkb=SimpleNamespace(set_llm=lambda llm: None),
        watcher=SimpleNamespace(set_judge=lambda judge: None),
        llm=agent.llm,
        llms=[],
        retired=[],
        prefetcher=None,
    )


def _write_config(work_dir, mutate) -> tuple[str, Settings]:
    raw = copy.deepcopy(BASE)
    mutate(raw)
    path = work_dir / "config.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    settings = check_config(copy.deepcopy(raw), quiet=True)[2]
    assert settings is not None
    return str(path), settings


async def test_console_thread_reload_updates_limiter(work_dir) -> None:
    """保存与机器人不在同一线程：投递回去之后，并发闸必须真的换了上限。"""
    path, settings = _write_config(work_dir, lambda raw: None)
    context = _context(settings)
    reload = make_reloader(context, path, asyncio.get_running_loop())

    _write_config(work_dir, lambda raw: raw["concurrency"].update({"max_concurrent": 16}))
    result = await asyncio.to_thread(reload)

    assert result["ok"] is True
    assert "concurrency.max_concurrent" in result["hot"]
    assert context.pipeline.limiter.limit == 16
    assert context.pipeline.queue_wait_s == settings.behavior.concurrency.queue_wait_s


async def test_console_thread_reload_swaps_model_client(work_dir) -> None:
    path, settings = _write_config(work_dir, lambda raw: None)
    context = _context(settings)
    previous = context.agent.llm
    reload = make_reloader(context, path, asyncio.get_running_loop())

    _write_config(work_dir, lambda raw: raw["llm"].update({"model": "deepseek-pro"}))
    result = await asyncio.to_thread(reload)

    assert result["ok"] is True
    assert "llm" in result["rebuilt"]
    assert context.agent.llm_cfg.model == "deepseek-pro"
    assert context.agent.llm is not previous
    # 旧客户端留到退出时释放：在飞请求可能还在用它
    assert previous in context.retired
    for client in context.llms:
        await client.aclose()


async def test_reload_reports_restart_for_bound_resources(work_dir) -> None:
    path, settings = _write_config(work_dir, lambda raw: None)
    context = _context(settings)
    reload = make_reloader(context, path, asyncio.get_running_loop())

    _write_config(work_dir, lambda raw: raw["webui"].update({"port": 9999}))
    result = await asyncio.to_thread(reload)

    assert result["ok"] is True
    assert result["hot"] == []
    assert result["restart"][0]["fields"] == ["webui.port"]
    assert context.settings.behavior.webui.port == 8787


async def test_reload_rejects_invalid_file(work_dir) -> None:
    path, settings = _write_config(work_dir, lambda raw: None)
    context = _context(settings)
    reload = make_reloader(context, path, asyncio.get_running_loop())

    broken = copy.deepcopy(BASE)
    broken["llm"]["model"] = ""
    (work_dir / "config.yaml").write_text(yaml.safe_dump(broken, allow_unicode=True), encoding="utf-8")

    result = await asyncio.to_thread(reload)

    assert result["ok"] is False
    assert "校验没过" in result["message"]


async def test_save_through_console_thread_applies(work_dir) -> None:
    """生产的线程模型：HTTP 线程保存 → 投递回事件循环 → 响应里带生效清单。"""
    path, settings = _write_config(work_dir, lambda raw: None)
    context = _context(settings)
    state = console._State(
        config_path=Path(path),
        settings=settings,
        started_at=0.0,
        reloader=make_reloader(context, path, asyncio.get_running_loop()),
    )

    status, body = await asyncio.to_thread(
        state.save, {"concurrency.max_concurrent": 16}, None, False
    )

    assert status == 200
    assert body["restart_required"] is False
    assert "concurrency.max_concurrent" in body["reload"]["hot"]
    assert context.pipeline.limiter.limit == 16


def test_sticker_learning_client_uses_fixed_sampling(monkeypatch) -> None:
    from stellar import app

    built = []
    marker = object()
    monkeypatch.setattr(app, "_build_llm", lambda cfg: built.append(cfg) or marker)
    settings = _settings({"llm": {"temperature": 0.8, "max_tokens": 6000}})
    assert app._build_sticker_llm(settings) is marker
    cfg = built[0]
    assert cfg.temperature == 0
    assert cfg.max_tokens == 300
    assert cfg.max_retries == 0
    assert cfg.thinking == "disabled"
    assert cfg.reasoning_effort is None
    assert settings.behavior.llm.temperature == 0.8


def test_sticker_learning_uses_top_level_or_selected_profile(monkeypatch) -> None:
    from stellar import app

    built = []
    monkeypatch.setattr(app, "_build_llm", lambda cfg: built.append(cfg) or object())
    profiles = {
        "items": [
            {"id": "main", "llm": {"provider": "openai", "api_key": "sk-main", "model": "main-model"}},
            {"id": "vision", "llm": {"provider": "openai", "api_key": "sk-vision", "model": "vision-model"}},
        ],
        "role_presets": [{"id": "default", "roles": {"chat": "main"}}],
    }
    settings = _settings({"profiles": profiles})
    app._build_sticker_llm(settings)
    assert built[-1].model == "main-model"
    assert built[-1].api_key == "sk-main"
    settings.behavior.stickers.learn_profile = "vision"
    app._build_sticker_llm(settings)
    assert built[-1].model == "vision-model"
    assert built[-1].api_key == "sk-vision"
    settings.behavior.stickers.learn_profile = "missing"
    assert app._build_sticker_llm(settings) is None
    assert len(built) == 2


async def test_sticker_learning_enable_rebuilds_client(monkeypatch) -> None:
    from stellar import app

    settings = _settings({"stickers": {"learn_enabled": False}})
    context = _context(settings)
    updates, clients = [], []
    context.stickers = SimpleNamespace(set_config=updates.append, set_llm=clients.append)
    context.sticker_llm = None
    marker = FakeLLMClient()
    monkeypatch.setattr(app, "_build_llm", lambda cfg: marker)
    result = await app.hot_reload(context, _settings({"stickers": {"learn_enabled": True}}))
    assert "stickers" in result.rebuilt
    assert updates[-1].learn_enabled
    assert updates[-1] is not settings.behavior.stickers
    assert clients == [marker]
    assert marker in context.llms

    result = await app.hot_reload(context, _settings({"stickers": {"learn_enabled": False}}))
    assert "stickers" in result.rebuilt
    assert clients[-1] is None
    assert marker in context.retired
    assert marker not in context.llms


async def test_profiles_rebuild_refreshes_all_dependent_components(tmp_path, monkeypatch) -> None:
    from stellar import app

    current = _settings({"video": {"enabled": True, "profile": ""}})
    context = _context(current)
    built: list[Any] = []
    monkeypatch.setattr(app, "_build_llm", lambda cfg: built.append(cfg) or FakeLLMClient())

    style_llms: list[Any] = []
    groupkb_llms: list[Any] = []
    judge_default: list[Any] = []
    judge_group: list[Any] = []
    sticker_llm: list[Any] = []
    context.style = SimpleNamespace(set_llm=style_llms.append)
    context.groupkb = SimpleNamespace(set_llm=groupkb_llms.append)
    context.judge = SimpleNamespace(
        set_llm=judge_default.append,
        set_llm_for_group=judge_group.append,
    )
    context.stickers = SimpleNamespace(set_config=lambda cfg: None, set_llm=sticker_llm.append)
    context.sticker_llm = None
    context.video_llm = None
    context.retired = []

    fresh = _settings(
        {
            "profiles": {
                "items": [
                    {
                        "id": "p1",
                        "name": "贵模型",
                        "llm": {"provider": "deepseek", "api_key": "sk-pro", "model": "deepseek-pro"},
                    }
                ],
                "role_presets": [{"id": "default", "roles": {"chat": "p1"}}],
                "bindings": [{"group": "g1", "preset": "default"}],
            },
            "video": {"enabled": True, "profile": "p1"},
        }
    )

    result = await app.hot_reload(context, fresh)

    assert "llm" in result.rebuilt
    assert "stickers" in result.rebuilt
    assert "video" in result.rebuilt
    # 路由池换到新预设与新客户端
    assert context.agents.resolve("group", "g1").profile == "p1"
    assert context.agents.resolve("group", "g1").agent is context.agent
    assert context.agent.llm_cfg.model == "deepseek-pro"
    assert style_llms[-1] is context.llm
    assert groupkb_llms[-1] is context.llm
    assert judge_default[-1] is context.llm
    assert judge_group[-1] == context.agents.join_prefilter_llm
    assert sticker_llm and context.sticker_llm is not None
    assert built, "profiles 重建应调用模型客户端工厂"

    for client in context.llms:
        await client.aclose()


def test_direct_config_hot_reloads(tmp_path) -> None:
    from stellar.config.groupconfig import DirectConfigStore

    current = _settings()
    store = DirectConfigStore(tmp_path / "direct-config", current.behavior)
    store.patch_user("u1", set_sections={"reply": {"max_chars": 777}})
    fresh = _settings(
        {
            "direct": {"enabled": False, "access_mode": "allowlist", "record_chat": False},
            "reply": {"max_chars": 900},
            "agent": {"max_tool_rounds": 4},
        }
    )

    plan = apply_hot(current, fresh)

    assert current.behavior.direct.enabled is False
    assert current.behavior.direct.access_mode == "allowlist"
    assert current.behavior.direct.record_chat is False
    assert "direct.enabled" in plan.hot
    assert "direct.access_mode" in plan.hot
    assert "direct.record_chat" in plan.hot
    effective = store.resolve("u1")
    assert effective.reply.max_chars == 777, "私聊显式覆盖保持不动"
    assert effective.agent.max_tool_rounds == 4, "未覆盖字段跟随全局热更"


async def test_media_prefetch_hot_reloads_and_revalidates_group_config(tmp_path) -> None:
    from stellar import app
    from stellar.config import GroupConfigStore

    current = _settings({"media": {"prefetch_images": True}})
    plan = apply_hot(current, _settings({"media": {"prefetch_images": False}}))
    assert current.behavior.media.prefetch_images is False
    assert not plan.restart

    settings = _settings({"tts": {"enabled": True, "provider": "deepseek", "api_key": "k"}})
    context = _context(settings)
    store = GroupConfigStore(tmp_path / "group-config", settings.behavior)
    store.patch_group("g-tts", set_sections={"tts": {"voice_id": "stella"}})
    context.group_config = store

    fresh = _settings(
        {
            "tts": {
                "enabled": True,
                "provider": "amiya",
                "base_url": "http://127.0.0.1:9880",
                "ref_audio_path": "ref.wav",
                "prompt_text": "你好",
            }
        }
    )
    await app.hot_reload(context, fresh)
    assert "tts" not in store.override_sections("g-tts")

