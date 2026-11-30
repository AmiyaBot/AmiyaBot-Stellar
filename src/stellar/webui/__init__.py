"""配置控制台：网页修改 ``config.yaml``，保留注释、原子写、默认只绑本机。

对外入口：常驻模式 :func:`~stellar.webui.server.start_console`、配置坏掉时的救援模式
:func:`~stellar.webui.server.run_rescue_console`，以及装配根用来挂数据页的
:class:`~stellar.webui.server.PageSource`。
字段表在 :mod:`stellar.webui.schema`，写盘在 :mod:`stellar.webui.yamlpatch`。
"""

from stellar.webui.server import ConsoleHandle, PageSource, run_rescue_console, start_console

__all__ = ["ConsoleHandle", "PageSource", "run_rescue_console", "start_console"]
