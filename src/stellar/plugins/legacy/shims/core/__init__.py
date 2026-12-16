"""``core`` 顶层兼容垫片：重导出插件常用的符号与类。"""

from stellar.plugins.legacy.api import (
    AmiyaBotPluginInstance,
    Equal,
    GroupConfig,
    LazyLoadPluginInstance,
    PluginInstance,
    Requirement,
)
from stellar.plugins.legacy.hooks import event_bus
from stellar.plugins.legacy.message import Chain, Message
from stellar.plugins.legacy.shims.amiyabot.log import log

__all__ = [
    "AmiyaBotPluginInstance",
    "Chain",
    "Equal",
    "GroupConfig",
    "LazyLoadPluginInstance",
    "Message",
    "PluginInstance",
    "Requirement",
    "event_bus",
    "log",
]
