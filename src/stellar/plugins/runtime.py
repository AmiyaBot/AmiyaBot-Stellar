"""插件运行时：衔接 ``PluginManager`` 与纯逻辑分发器，实现 ``PluginDispatcher`` 契约。"""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Awaitable, Callable
from typing import Any

from stellar.config.models import PluginsConfig
from stellar.core.contracts import PluginDecision, PluginReply, RequestContext
from stellar.core.logging import get_logger
from stellar.plugins.dispatcher import (
    HandlerCandidate,
    HandlerEntry,
    handler_accepts_context,
    match_keywords,
    rank_candidates,
    snapshot_from_context,
)
from stellar.plugins.legacy.message import Message, VerifyResult, reply_from_result
from stellar.plugins.manager import PluginManager


async def _call_maybe_async(func: Callable[..., Any], *args: Any, timeout_s: float) -> Any:
    res = func(*args)
    if inspect.isawaitable(res):
        return await asyncio.wait_for(res, timeout=timeout_s)
    return res


def _parse_verify_result(raw: Any, default_level: int) -> tuple[bool, int, Any]:
    if isinstance(raw, tuple):
        if len(raw) >= 3:
            return bool(raw[0]), int(raw[1]), raw[2]
        if len(raw) == 2:
            return bool(raw[0]), int(raw[1]), None
        if len(raw) == 1:
            return bool(raw[0]), default_level, None
        return False, default_level, None
    return bool(raw), default_level, None


class PluginRuntime:
    """把一次 ``RequestContext`` 投给已加载插件，带超时隔离与钩子回调。"""

    def __init__(self, manager: PluginManager, cfg: PluginsConfig | None = None) -> None:
        self._manager = manager
        self._cfg = cfg or PluginsConfig()

    def has_ambient_handlers(self) -> bool:
        """当前是否启用且存在可无 @ 触发（``check_prefix=False``）的处理器。"""
        if not self._cfg.enabled or not self._cfg.allow_unmentioned:
            return False
        for rec in self._manager.loaded_records():
            for spec in getattr(rec.instance, "_handlers", ()) or ():
                if spec.check_prefix is False and not spec.direct_only:
                    return True
        return False

    async def _run_hooks(
        self,
        records: list[Any],
        hook_name: str,
        msg: Message,
        *,
        session_key: str,
        timeout_s: float,
    ) -> str | None:
        """依次执行各插件钩子；``message_before_handle`` 返回 ``False`` 时返回拦截插件 id。"""
        for rec in records:
            hooks = (getattr(rec.instance, "_hooks", None) or {}).get(hook_name) or ()
            for fn in hooks:
                try:
                    sig = inspect.signature(fn)
                    argc = len(sig.parameters)
                    args = (msg,) if argc <= 1 else (msg, *(None for _ in range(argc - 1)))
                    res = await _call_maybe_async(fn, *args, timeout_s=timeout_s)
                    if hook_name == "message_before_handle" and res is False:
                        return rec.info.plugin_id
                except Exception as exc:
                    get_logger(session_key, stage="plugin").warning(
                        f"plugin hook failed hook={hook_name} plugin={rec.info.plugin_id} "
                        f"err={type(exc).__name__}: {exc}"
                    )
        return None

    async def dispatch(
        self,
        ctx: RequestContext,
        trigger: str,
        *,
        send: Callable[[PluginReply], Awaitable[None]] | None = None,
    ) -> PluginDecision:
        if not self._cfg.enabled:
            return PluginDecision()
        records = self._manager.loaded_records()
        if not records:
            return PluginDecision()

        started = time.monotonic()
        timeout_s = max(0.1, float(self._cfg.handler_timeout_s))
        snap = snapshot_from_context(ctx, trigger)
        sent_replies: list[PluginReply] = []

        async def _emit(reply: PluginReply) -> None:
            sent_replies.append(reply)
            if send is not None:
                await send(reply)

        msg = Message.from_context(ctx, send_cb=_emit)
        await self._run_hooks(records, "message_created", msg, session_key=ctx.session_key, timeout_s=timeout_s)
        blocked_by = await self._run_hooks(
            records, "message_before_handle", msg, session_key=ctx.session_key, timeout_s=timeout_s
        )
        if blocked_by is not None:
            return PluginDecision(
                matched=True,
                silent=True,
                plugin_id=blocked_by,
                handler="message_before_handle",
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )

        candidates: list[HandlerCandidate] = []
        failed_verify: tuple[str, str] | None = None
        record_map = {rec.info.plugin_id: rec for rec in records}

        for rec in records:
            specs = getattr(rec.instance, "_handlers", ()) or ()
            for idx, spec in enumerate(specs):
                if not handler_accepts_context(spec, snap):
                    continue
                entry = HandlerEntry(
                    plugin_id=rec.info.plugin_id,
                    plugin_priority=rec.info.priority,
                    load_order=rec.load_order,
                    handler_index=idx,
                    spec=spec,
                    instance=rec.instance,
                )
                if spec.verify is not None:
                    try:
                        raw = await _call_maybe_async(spec.verify, msg, timeout_s=timeout_s)
                    except Exception as exc:
                        get_logger(ctx.session_key, stage="plugin").warning(
                            f"plugin verify failed plugin={rec.info.plugin_id} handler={spec.name} "
                            f"err={type(exc).__name__}: {exc}"
                        )
                        if failed_verify is None:
                            failed_verify = (rec.info.plugin_id, spec.name)
                        continue
                    ok, weight, keypoint = _parse_verify_result(raw, spec.level)
                    if ok:
                        candidates.append(HandlerCandidate(entry=entry, weight=weight, keypoint=keypoint))
                elif spec.keywords is not None and not snap.is_placeholder:
                    if match_keywords(spec.keywords, snap.raw_text):
                        candidates.append(HandlerCandidate(entry=entry, weight=spec.level))

        if not candidates:
            elapsed = int((time.monotonic() - started) * 1000)
            if failed_verify is not None:
                return PluginDecision(
                    matched=True,
                    failed=True,
                    plugin_id=failed_verify[0],
                    handler=failed_verify[1],
                    elapsed_ms=elapsed,
                )
            return PluginDecision(elapsed_ms=elapsed)

        winner = rank_candidates(candidates)[0]
        entry = winner.entry
        msg.verify = VerifyResult(result=True, weight=winner.weight, keypoint=winner.keypoint)

        try:
            result = await _call_maybe_async(entry.spec.func, msg, timeout_s=timeout_s)
            converted = reply_from_result(result)
            if converted is not None:
                await _emit(converted)
        except Exception as exc:
            get_logger(ctx.session_key, stage="plugin").warning(
                f"plugin handler failed plugin={entry.plugin_id} handler={entry.spec.name} "
                f"replied={bool(sent_replies)} err={type(exc).__name__}: {exc}"
            )
            return PluginDecision(
                matched=True,
                replied=bool(sent_replies),
                failed=True,
                plugin_id=entry.plugin_id,
                handler=entry.spec.name,
                replies=sent_replies,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )

        await self._run_hooks(records, "message_after_handle", msg, session_key=ctx.session_key, timeout_s=timeout_s)
        if sent_replies:
            rec = record_map.get(entry.plugin_id)
            if rec is not None:
                rec.info.handled_count += 1
        return PluginDecision(
            matched=True,
            replied=bool(sent_replies),
            silent=not sent_replies,
            plugin_id=entry.plugin_id,
            handler=entry.spec.name,
            replies=sent_replies,
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )


__all__ = ["PluginRuntime"]
