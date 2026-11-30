"""统一日志格式：注入 ``session_key`` / ``stage`` 默认值，并提供带上下文的 logger。

格式::

    <时间戳> INFO    stellar.llm session=group:1:2 stage=llm 收到响应

``DefaultFieldFilter`` 会为缺失的 ``session_key/stage/round/tool`` 填 ``-``，
因此任何 ``logger.info("x")`` 都不会因格式化缺字段而抛 KeyError。
"""

from __future__ import annotations

import logging
from collections.abc import MutableMapping
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

DEFAULT_SESSION_KEY = "-"
DEFAULT_STAGE = "-"

LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s session=%(session_key)s stage=%(stage)s %(message)s"
LOG_DATEFMT = "%Y-%m-%d %H:%M:%S"

# 允许在日志里出现的上下文字段及其默认值
_DEFAULT_FIELDS: tuple[tuple[str, Any], ...] = (
    ("session_key", DEFAULT_SESSION_KEY),
    ("stage", DEFAULT_STAGE),
    ("round", "-"),
    ("tool", "-"),
)

_LOGGER_NAME = "stellar"

# 第三方库的 INFO 噪音（HTTP 请求日志会淹没会话日志），统一压到 WARNING
_NOISY_LOGGERS = ("httpx2", "httpx", "httpcore2", "httpcore", "mcp", "openai", "anyio", "asyncio")


class DefaultFieldFilter(logging.Filter):
    """为缺少上下文字段的日志记录补默认值，避免格式化异常。"""

    def filter(self, record: logging.LogRecord) -> bool:
        for field, default in _DEFAULT_FIELDS:
            if not hasattr(record, field) or getattr(record, field) in (None, ""):
                setattr(record, field, default)
        return True


def setup_logging(
    level: str = "INFO",
    fmt: str = LOG_FORMAT,
    log_file: str | None = None,
) -> None:
    """初始化根 logger（幂等：重复调用不会叠加 handler）。

    ``log_file`` 非空时，额外给 ``stellar`` logger 挂一个滚动文件。为什么不挂 root：
    ``amiyabot`` 自己已经往 ``logs/running.log`` 写同一批框架日志，而且它的 logger
    会 propagate 到 root——挂 root 会把框架消息在文件里重复一遍，反而更难查。
    """
    root = logging.getLogger()
    numeric_level = getattr(logging, str(level).upper(), logging.INFO)

    handler_found = False
    for handler in root.handlers:
        if getattr(handler, "_stellar_managed", False):
            handler_found = True
            handler.setFormatter(logging.Formatter(fmt, datefmt=LOG_DATEFMT))
            for existing in list(handler.filters):
                if isinstance(existing, DefaultFieldFilter):
                    handler.removeFilter(existing)
            handler.addFilter(DefaultFieldFilter())

    if not handler_found:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter(fmt, datefmt=LOG_DATEFMT))
        handler.addFilter(DefaultFieldFilter())
        # 打标记，便于测试/重复调用时识别本项目安装的 handler
        handler._stellar_managed = True
        root.addHandler(handler)

    root.setLevel(numeric_level)

    # 第三方库降噪：仅在 DEBUG 级别时保留其 INFO 日志，方便排障
    noisy_level = logging.DEBUG if numeric_level <= logging.DEBUG else logging.WARNING
    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(noisy_level)

    if log_file:
        _attach_file_handler(log_file, fmt, numeric_level)


# 已挂载的文件 handler 路径。用模块级状态而不是给 handler 打标记：
# ``setattr(handler, 常量, …)`` 会触发 ruff B010，而这个标记没有任何动态语义。
_FILE_LOG_PATH: str | None = None


def _attach_file_handler(path: str, fmt: str, level: int) -> None:
    """给 ``stellar`` logger 挂滚动文件；写不进去就静默跳过。

    日志落盘失败（只读挂载、目录无权限、磁盘满）绝不能拖垮机器人：
    它只影响事后排障，不影响这一轮回不回消息。
    """
    global _FILE_LOG_PATH

    base = logging.getLogger(_LOGGER_NAME)
    if _FILE_LOG_PATH == path:
        return

    try:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = RotatingFileHandler(
            target,
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
    except OSError:
        return

    handler.setFormatter(logging.Formatter(fmt, datefmt=LOG_DATEFMT))
    handler.addFilter(DefaultFieldFilter())
    handler.setLevel(level)
    base.addHandler(handler)
    _FILE_LOG_PATH = path


class _ContextLogger(logging.LoggerAdapter):
    """在每条日志上附加 ``session_key`` / ``stage``。"""

    def process(
        self,
        msg: Any,
        kwargs: MutableMapping[str, Any],
    ) -> tuple[Any, MutableMapping[str, Any]]:
        extra = dict(self.extra or {})
        # 调用方可通过 extra= 覆盖上下文（例如跨会话复用 logger 时）
        extra.update(kwargs.get("extra") or {})
        kwargs["extra"] = extra
        return msg, kwargs


def get_logger(session_key: str = DEFAULT_SESSION_KEY, stage: str = DEFAULT_STAGE) -> logging.LoggerAdapter:
    """取一个带 ``session_key`` 与 ``stage`` 上下文的 logger。

    logger 名为 ``stellar`` 或 ``stellar.<stage>``，便于按阶段过滤。
    """
    name = _LOGGER_NAME if stage in (DEFAULT_STAGE, None) else f"{_LOGGER_NAME}.{stage}"
    base = logging.getLogger(name)
    return _ContextLogger(base, {"session_key": session_key or DEFAULT_SESSION_KEY, "stage": stage or DEFAULT_STAGE})


__all__ = [
    "DEFAULT_SESSION_KEY",
    "DEFAULT_STAGE",
    "DefaultFieldFilter",
    "LOG_DATEFMT",
    "LOG_FORMAT",
    "get_logger",
    "setup_logging",
]
