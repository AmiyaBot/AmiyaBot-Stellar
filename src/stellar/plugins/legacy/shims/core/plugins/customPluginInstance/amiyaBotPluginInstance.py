"""``core.plugins.customPluginInstance.amiyaBotPluginInstance`` 兼容垫片。"""

from typing import Any

from stellar.plugins.legacy.api import AmiyaBotPluginInstance

JSON_VALUE_TYPE = Any
CONFIG_TYPE = Any
DYNAMIC_CONFIG_TYPE = Any

__all__ = [
    "AmiyaBotPluginInstance",
    "CONFIG_TYPE",
    "DYNAMIC_CONFIG_TYPE",
    "JSON_VALUE_TYPE",
]
