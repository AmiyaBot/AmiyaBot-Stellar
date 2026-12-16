"""``amiyabot.builtin.message`` 兼容垫片。"""

from stellar.plugins.legacy.api import Equal
from stellar.plugins.legacy.message import Message, VerifyResult

MessageStructure = Message

__all__ = ["Equal", "Message", "MessageStructure", "VerifyResult"]
