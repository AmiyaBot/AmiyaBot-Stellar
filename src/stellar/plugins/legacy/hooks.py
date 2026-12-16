"""旧插件进程内事件总线与轻量定时任务调度器。"""

from __future__ import annotations

import asyncio
import datetime
import inspect
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from stellar.core.logging import get_logger

_log = get_logger(stage="plugin")


class EventBus:
    """进程内事件发布/订阅（仅插件间通信使用）。"""

    def __init__(self) -> None:
        self._subscribers: dict[str, list[Callable[..., Any]]] = defaultdict(list)

    def subscribe(self, event_name: str, handler: Callable[..., Any] | None = None) -> Any:
        """支持直接调用 ``subscribe(name, fn)`` 或作装饰器 ``@subscribe(name)``。"""
        if handler is None:
            def _decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
                self.subscribe(event_name, fn)
                return fn

            return _decorator
        if handler not in self._subscribers[event_name]:
            self._subscribers[event_name].append(handler)
        return handler

    def unsubscribe(self, event_name: str, handler: Callable[..., Any] | None = None) -> None:
        if handler is None:
            self._subscribers.pop(event_name, None)
            return
        items = self._subscribers.get(event_name)
        if items and handler in items:
            items.remove(handler)

    async def publish(self, event_name: str, *args: Any, **kwargs: Any) -> None:
        for handler in list(self._subscribers.get(event_name, ())):
            try:
                res = handler(*args, **kwargs)
                if inspect.isawaitable(res):
                    await res
            except Exception as exc:
                _log.warning(f"event_bus handler failed event={event_name} err={type(exc).__name__}: {exc}")


event_bus = EventBus()


def _match_cron_field(expr: Any, value: int, *, low: int, high: int) -> bool:
    if expr is None or expr == "*":
        return True
    if isinstance(expr, int):
        return expr == value
    for part in str(expr).split(","):
        token = part.strip()
        if not token:
            continue
        step = 1
        if "/" in token:
            token, step_raw = token.split("/", 1)
            step = max(1, int(step_raw))
        if token == "*":
            if (value - low) % step == 0:
                return True
            continue
        if "-" in token:
            start_s, end_s = token.split("-", 1)
            start, end = int(start_s), int(end_s)
            if start <= value <= end and (value - start) % step == 0:
                return True
            continue
        if int(token) == value:
            return True
    return False


def _cron_matches(cron: dict[str, Any], now: datetime.datetime) -> bool:
    if "second" in cron and not _match_cron_field(cron["second"], now.second, low=0, high=59):
        return False
    if "minute" in cron and not _match_cron_field(cron["minute"], now.minute, low=0, high=59):
        return False
    if "hour" in cron and not _match_cron_field(cron["hour"], now.hour, low=0, high=23):
        return False
    if "day" in cron and not _match_cron_field(cron["day"], now.day, low=1, high=31):
        return False
    if "month" in cron and not _match_cron_field(cron["month"], now.month, low=1, high=12):
        return False
    if "day_of_week" in cron and not _match_cron_field(cron["day_of_week"], now.weekday(), low=0, high=6):
        return False
    return True


async def _invoke_task(func: Callable[..., Any], plugin_id: str) -> None:
    try:
        sig = inspect.signature(func)
        res = func(None) if len(sig.parameters) >= 1 else func()
        if inspect.isawaitable(res):
            await res
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        _log.warning(f"timed_task failed plugin={plugin_id} err={type(exc).__name__}: {exc}")


class TimedTaskScheduler:
    """按插件管理 ``timed_task`` 协程任务，随 ``PluginManager`` 启停。"""

    def __init__(self) -> None:
        self._tasks: dict[str, list[asyncio.Task[None]]] = {}

    def start_plugin(self, plugin_id: str, specs: list[Any]) -> None:
        self.stop_plugin(plugin_id)
        if not specs:
            return
        created: list[asyncio.Task[None]] = []
        for spec in specs:
            if spec.each is not None and float(spec.each) > 0:
                created.append(asyncio.create_task(self._run_interval(plugin_id, spec)))
            elif spec.trigger == "cron" or spec.cron:
                created.append(asyncio.create_task(self._run_cron(plugin_id, spec)))
        if created:
            self._tasks[plugin_id] = created

    def stop_plugin(self, plugin_id: str) -> None:
        tasks = self._tasks.pop(plugin_id, [])
        for task in tasks:
            task.cancel()

    def stop_all(self) -> None:
        for plugin_id in list(self._tasks):
            self.stop_plugin(plugin_id)

    async def _run_interval(self, plugin_id: str, spec: Any) -> None:
        interval = max(0.05, float(spec.each))
        if spec.run_when_added:
            await _invoke_task(spec.func, plugin_id)
        while True:
            await asyncio.sleep(interval)
            await _invoke_task(spec.func, plugin_id)

    async def _run_cron(self, plugin_id: str, spec: Any) -> None:
        last_slot: tuple[int, ...] | None = None
        step_s = 1.0 if "second" in spec.cron else 15.0
        if spec.run_when_added:
            await _invoke_task(spec.func, plugin_id)
        while True:
            now = datetime.datetime.now()
            slot = (
                (now.year, now.month, now.day, now.hour, now.minute, now.second)
                if "second" in spec.cron
                else (now.year, now.month, now.day, now.hour, now.minute)
            )
            if slot != last_slot and _cron_matches(spec.cron, now):
                last_slot = slot
                await _invoke_task(spec.func, plugin_id)
            await asyncio.sleep(step_s)


__all__ = ["EventBus", "TimedTaskScheduler", "event_bus"]
