"""日志落盘：结构化日志必须能被 grep 到。

为什么单独测这个：``logs/running.log`` 是框架自己写的文件，里面**没有**一行
``stellar.*``。线上排障时按习惯去翻那个文件，会得到「一切正常」的错觉——
参与度、工具调用、降级原因全都不在里面。
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from stellar.core import logging as stellar_logging
from stellar.core.logging import get_logger, setup_logging


@pytest.fixture(autouse=True)
def _detach_file_handler():
    """用例结束后摘掉文件 handler，否则后续用例会往已删除的临时目录写。"""
    yield
    base = logging.getLogger("stellar")
    for handler in list(base.handlers):
        base.removeHandler(handler)
        handler.close()
    # 幂等标记也要一起清：否则下一个用例传新路径时会被当成「已挂载」直接跳过
    stellar_logging._FILE_LOG_PATH = None


def test_setup_logging_writes_stellar_lines_to_file(tmp_path: Path) -> None:
    """默认级别下，业务日志必须真的落到文件里。"""
    target = tmp_path / "nested" / "stellar.log"
    setup_logging("INFO", log_file=str(target))

    get_logger("group:1", stage="ambient").info("silent reason=low_confidence score=0.46")

    for handler in logging.getLogger("stellar").handlers:
        handler.flush()

    text = target.read_text(encoding="utf-8")
    assert "session=group:1" in text
    assert "stage=ambient" in text
    assert "score=0.46" in text
    assert "None" not in text, "缺失字段必须被 DefaultFieldFilter 补成 -"


def test_setup_logging_is_idempotent_for_file_handler(tmp_path: Path) -> None:
    """重复初始化不能叠加 handler（否则每行日志写两遍）。"""
    target = tmp_path / "stellar.log"
    setup_logging("INFO", log_file=str(target))
    setup_logging("INFO", log_file=str(target))

    assert len(logging.getLogger("stellar").handlers) == 1


def test_unwritable_log_file_does_not_raise() -> None:
    """日志落盘失败只影响排障，不能拖垮机器人。"""
    setup_logging("INFO", log_file="/proc/definitely/not/writable/stellar.log")
    assert logging.getLogger("stellar").handlers == []
