"""旧插件视角的 ``amiyabot`` 顶层兼容包。"""

from stellar.plugins.legacy.api import Equal, GroupConfig, PluginInstance
from stellar.plugins.legacy.hooks import event_bus
from stellar.plugins.legacy.message import Chain, Message
from stellar.plugins.legacy.shims.amiyabot.builtin.messageChain.element import ChainBuilder, InlineKeyboard
from stellar.plugins.legacy.shims.amiyabot.log import LoggerMa, log


class QQGuildBotInstance:
    """类型标注兼容占位。"""


class KOOKBotInstance:
    """类型标注兼容占位。"""


__all__ = [
    "Chain",
    "ChainBuilder",
    "Equal",
    "GroupConfig",
    "InlineKeyboard",
    "KOOKBotInstance",
    "LoggerMa",
    "Message",
    "PluginInstance",
    "QQGuildBotInstance",
    "event_bus",
    "log",
]
