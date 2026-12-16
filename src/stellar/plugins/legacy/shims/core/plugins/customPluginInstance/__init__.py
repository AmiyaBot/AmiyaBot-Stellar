"""``core.plugins.customPluginInstance`` 兼容垫片。"""

from stellar.plugins.legacy.api import (
    AmiyaBotPluginInstance,
    LazyLoadPluginInstance,
    Requirement,
)

__all__ = ["AmiyaBotPluginInstance", "LazyLoadPluginInstance", "Requirement"]
