"""旧版 ``PluginInstance`` 与 ``AmiyaBotPluginInstance`` API 复刻。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from stellar.core.logging import get_logger
from stellar.plugins.legacy.config import PluginConfigStore

_log = get_logger(stage="plugin")


class Equal:
    """精确相等关键词匹配标记。"""

    def __init__(self, content: str) -> None:
        self.content = content


@dataclass(frozen=True)
class GroupConfig:
    """群开关配置标记（兼容旧版 ``group_id=GroupConfig(...)`` 签名）。"""

    group_id: str
    allow_direct: bool = False
    check_prefix: bool | None = None


@dataclass(frozen=True)
class Requirement:
    """插件间依赖声明。"""

    plugin_id: str
    version: str = ""
    official: bool = False


@dataclass
class LegacyHandlerSpec:
    """单条 ``@bot.on_message(...)`` 注册项。"""

    func: Callable[..., Any]
    keywords: Any = None
    verify: Callable[..., Any] | None = None
    level: int = 1
    group_id: str | GroupConfig | None = None
    check_prefix: bool | list[str] | None = None
    allow_direct: bool | None = None
    direct_only: bool = False
    name: str = ""


@dataclass
class TimedTaskSpec:
    """单条 ``@bot.timed_task(...)`` 注册项。"""

    func: Callable[..., Any]
    each: float | None = None
    trigger: str = "interval"
    cron: dict[str, Any] = field(default_factory=dict)
    run_when_added: bool = False
    sub_tag: str = ""


class PluginInstance:
    """框架原生插件基类复刻：装饰器仅做元数据登记，不启动框架进程。"""

    def __init__(
        self,
        name: str,
        version: str,
        plugin_id: str,
        plugin_type: str | None = None,
        description: str | None = None,
        document: str | None = None,
        priority: int = 1,
    ) -> None:
        self.name = name
        self.version = version
        self.plugin_id = plugin_id
        self.plugin_type = plugin_type or ""
        self.description = description or ""
        self.document = document or ""
        self.priority = priority
        self._handlers: list[LegacyHandlerSpec] = []
        self._timed_tasks: list[TimedTaskSpec] = []
        self._hooks: dict[str, list[Callable[..., Any]]] = {
            "message_created": [],
            "message_before_handle": [],
            "message_after_handle": [],
            "message_after_send": [],
        }

    def on_message(
        self,
        group_id: GroupConfig | str | None = None,
        keywords: Any = None,
        verify: Callable[..., Any] | None = None,
        check_prefix: bool | list[str] | None = None,
        allow_direct: bool | None = None,
        direct_only: bool = False,
        level: int | None = None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            self._handlers.append(
                LegacyHandlerSpec(
                    func=func,
                    keywords=keywords,
                    verify=verify,
                    level=int(1 if level is None else level),
                    group_id=group_id,
                    check_prefix=check_prefix,
                    allow_direct=allow_direct,
                    direct_only=bool(direct_only),
                    name=getattr(func, "__name__", "handler"),
                )
            )
            return func

        return decorator

    def message_created(self, func: Callable[..., Any]) -> Callable[..., Any]:
        self._hooks["message_created"].append(func)
        return func

    def message_before_handle(self, func: Callable[..., Any]) -> Callable[..., Any]:
        self._hooks["message_before_handle"].append(func)
        return func

    def message_after_handle(self, func: Callable[..., Any]) -> Callable[..., Any]:
        self._hooks["message_after_handle"].append(func)
        return func

    def message_after_send(self, func: Callable[..., Any]) -> Callable[..., Any]:
        self._hooks["message_after_send"].append(func)
        return func

    def timed_task(
        self,
        each: float | None = None,
        trigger: str = "interval",
        run_when_added: bool = False,
        sub_tag: str = "",
        **cron: Any,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            self._timed_tasks.append(
                TimedTaskSpec(
                    func=func,
                    each=each,
                    trigger=trigger,
                    cron=dict(cron),
                    run_when_added=bool(run_when_added),
                    sub_tag=sub_tag,
                )
            )
            return func

        return decorator

    def on_event(self, event_name: Any = None, **kwargs: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """D 级不兼容：平台底层事件不会在运行期触发。"""

        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            _log.debug(f"plugin on_event ignored (unsupported) plugin={self.plugin_id} event={event_name}")
            return func

        return decorator

    def install(self) -> None:
        return None

    def load(self) -> None:
        return None

    def uninstall(self) -> None:
        return None


class AmiyaBotPluginInstance(PluginInstance):
    """旧宿主扩展插件基类复刻，支持配置管理与依赖声明。"""

    def __init__(
        self,
        name: str,
        version: str,
        plugin_id: str,
        plugin_type: str | None = None,
        description: str | None = None,
        document: str | None = None,
        priority: int = 1,
        instruction: str | None = None,
        requirements: list[Requirement] | None = None,
        channel_config_default: Any = None,
        channel_config_schema: Any = None,
        global_config_default: Any = None,
        global_config_schema: Any = None,
        deprecated_config_delete_days: int = 7,
    ) -> None:
        super().__init__(
            name=name,
            version=version,
            plugin_id=plugin_id,
            plugin_type=plugin_type,
            description=description,
            document=document,
            priority=priority,
        )
        self.instruction = instruction or ""
        self.requirements = list(requirements or [])
        self.global_config_default = global_config_default
        self.channel_config_default = channel_config_default
        self.global_config_schema = global_config_schema
        self.channel_config_schema = channel_config_schema
        self.deprecated_config_delete_days = deprecated_config_delete_days

        if global_config_default is None and channel_config_default is not None:
            raise ValueError("If you provide channel default, you must also provide global default.")

        self._config_store: PluginConfigStore | None = None
        if global_config_default is not None or channel_config_default is not None:
            self._config_store = PluginConfigStore(
                plugin_id=plugin_id,
                version=version,
                global_default=global_config_default,
                global_schema=global_config_schema,
                channel_default=channel_config_default,
                channel_schema=channel_config_schema,
            )

    def get_config(self, key: str | None = None, channel_id: str | None = None) -> Any:
        if self._config_store is None:
            return None
        return self._config_store.get_config(key, channel_id=channel_id)

    def set_config(self, key: str, value: Any, channel_id: str | None = None) -> None:
        if self._config_store is None:
            return
        self._config_store.set_config(key, value, channel_id=channel_id)


LazyLoadPluginInstance = AmiyaBotPluginInstance

__all__ = [
    "AmiyaBotPluginInstance",
    "Equal",
    "GroupConfig",
    "LazyLoadPluginInstance",
    "LegacyHandlerSpec",
    "PluginInstance",
    "Requirement",
    "TimedTaskSpec",
]
