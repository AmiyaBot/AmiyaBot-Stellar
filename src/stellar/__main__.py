"""CLI 入口：加载配置 → 打印可读错误（退出码 2）→ 启动事件循环。

只处理三类情况：``ConfigError``（打印清单后退出 2，或按 ``--rescue`` 起配置台）、
``KeyboardInterrupt``（优雅退出）与其余异常（交给默认异常钩子，便于定位真正的 bug）。
"""

from __future__ import annotations

import asyncio
import sys

from stellar.app import run
from stellar.config import DEFAULT_CONFIG_PATH, load_settings
from stellar.core.errors import ConfigError, render_config_error
from stellar.webui import run_rescue_console

RESCUE_FLAG = "--rescue"
CONFIG_FLAG = "--config"


def _parse_args(args: list[str]) -> tuple[str, bool]:
    """解析 ``--config <path>`` 与 ``--rescue``。

    不做完整参数框架：只有两个开关，argparse 的报错文案反而更难对上项目语气。
    """
    config_path = DEFAULT_CONFIG_PATH
    if CONFIG_FLAG in args:
        index = args.index(CONFIG_FLAG)
        if index + 1 < len(args):
            config_path = args[index + 1]
    return config_path, RESCUE_FLAG in args


def main(argv: list[str] | None = None) -> int:
    """程序入口，返回进程退出码。"""
    args = list(sys.argv[1:] if argv is None else argv)
    config_path, rescue = _parse_args(args)

    try:
        settings = load_settings(config_path)
    except ConfigError as exc:
        report = render_config_error(exc)
        print(report, file=sys.stderr)
        if rescue:
            # 救援模式：配置坏到起不来时，人唯一能用的界面是浏览器。
            # 不加参数时仍然立刻退出 2——CI 与 docker restart 不能被一个阻塞进程挂住。
            if run_rescue_console(config_path, report):
                print("配置台已退出。改好后重新运行 stellar。")
                return 0
            print("配置台没能启动（端口被占用？），可直接编辑配置文件。", file=sys.stderr)
        else:
            print(
                f"\n提示：加 {RESCUE_FLAG} 启动网页配置台，在浏览器里改完再重启。",
                file=sys.stderr,
            )
        return 2

    try:
        asyncio.run(run(settings, config_path))
    except KeyboardInterrupt:
        print("已收到中断信号，阿米娅先休息了。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
