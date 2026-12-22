"""纯逻辑插件匹配与全局候选排序（零网络、零框架、零异步副作用）。"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from stellar.core.contracts import PLACEHOLDER_TEXTS, RequestContext
from stellar.plugins.legacy.api import Equal, GroupConfig, LegacyHandlerSpec


@dataclass(frozen=True)
class MessageSnapshot:
    """供纯函数匹配的不可变消息视图。"""

    raw_text: str
    text: str
    channel: str
    channel_id: str
    origin: str
    is_direct: bool
    is_at: bool
    is_placeholder: bool


@dataclass(frozen=True)
class HandlerEntry:
    """注册在插件上的单个消息处理器描述。"""

    plugin_id: str
    plugin_priority: int
    load_order: int
    handler_index: int
    spec: LegacyHandlerSpec
    instance: Any = None


@dataclass(frozen=True)
class HandlerCandidate:
    """命中匹配规则的候选处理器。"""

    entry: HandlerEntry
    weight: int
    keypoint: Any = None


def snapshot_from_context(ctx: RequestContext, trigger: str) -> MessageSnapshot:
    """从 ``RequestContext`` 提取纯数据匹配快照并识别占位正文。"""
    text = (ctx.text or "").strip()
    raw = (ctx.raw_text or "").strip()
    is_placeholder = (raw in PLACEHOLDER_TEXTS) or (not raw and text in PLACEHOLDER_TEXTS)
    if raw in PLACEHOLDER_TEXTS:
        raw = ""
    if text in PLACEHOLDER_TEXTS:
        text = ""
    if not raw and not is_placeholder:
        raw = text
    return MessageSnapshot(
        raw_text=raw,
        text=text,
        channel=ctx.channel,
        channel_id=ctx.channel_id,
        origin=trigger or ctx.origin,
        is_direct=(ctx.channel == "direct"),
        is_at=(ctx.origin == "mention"),
        is_placeholder=is_placeholder,
    )


def handler_accepts_context(spec: LegacyHandlerSpec, snap: MessageSnapshot) -> bool:
    """检查处理器场景约束（私聊、前缀/旁听、群绑定）。"""
    if spec.direct_only and not snap.is_direct:
        return False
    if snap.is_direct:
        if not (spec.allow_direct is True or spec.direct_only):
            return False
    if snap.origin == "ambient":
        if spec.check_prefix is not False or spec.direct_only:
            return False

    group_rule = spec.group_id
    if isinstance(group_rule, GroupConfig):
        if snap.is_direct and not group_rule.allow_direct:
            return False
        if not snap.is_direct and group_rule.group_id and snap.channel_id != group_rule.group_id:
            return False
    elif isinstance(group_rule, str) and group_rule:
        if snap.channel_id != group_rule:
            return False
    return True


def match_keywords(keywords: Any, text: str) -> bool:
    """按旧框架语义匹配单个或列表关键词（子串 / ``Equal`` / 正则）。"""
    if keywords is None:
        return False
    if isinstance(keywords, Equal):
        return text.strip() == keywords.content
    if isinstance(keywords, re.Pattern):
        return bool(keywords.search(text))
    if isinstance(keywords, str):
        return keywords in text
    if isinstance(keywords, (list, tuple, set)):
        return any(match_keywords(item, text) for item in keywords)
    return False


def rank_candidates(candidates: Sequence[HandlerCandidate]) -> list[HandlerCandidate]:
    """全局排序：处理器权重降序 → 插件 ``priority`` 降序 → 加载顺序升序。"""
    return sorted(
        candidates,
        key=lambda cand: (
            -cand.weight,
            -cand.entry.plugin_priority,
            cand.entry.load_order,
            cand.entry.handler_index,
        ),
    )


__all__ = [
    "HandlerCandidate",
    "HandlerEntry",
    "MessageSnapshot",
    "handler_accepts_context",
    "match_keywords",
    "rank_candidates",
    "snapshot_from_context",
]
