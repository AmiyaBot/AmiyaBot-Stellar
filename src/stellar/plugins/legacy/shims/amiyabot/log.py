"""``amiyabot.log`` 兼容垫片。"""

from __future__ import annotations

from stellar.core.logging import get_logger


class LoggerMa:
    """把旧插件的 ``LoggerMa`` 桥接到 Stellar 的阶段日志。"""

    def __init__(self, name: str = "plugin") -> None:
        self._name = name
        self._log = get_logger(stage="plugin")

    def _fmt(self, msg: object) -> str:
        return f"[{self._name}] {msg}" if self._name else str(msg)

    def info(self, msg: object, *args: object, **kwargs: object) -> None:
        self._log.info(self._fmt(msg))

    def warning(self, msg: object, *args: object, **kwargs: object) -> None:
        self._log.warning(self._fmt(msg))

    def debug(self, msg: object, *args: object, **kwargs: object) -> None:
        self._log.debug(self._fmt(msg))

    def error(self, msg: object, *args: object, **kwargs: object) -> None:
        self._log.error(self._fmt(msg))

    def critical(self, msg: object, *args: object, **kwargs: object) -> None:
        self._log.error(self._fmt(msg))


LoggerManager = LoggerMa
log = LoggerMa("legacy")

__all__ = ["LoggerMa", "LoggerManager", "log"]
