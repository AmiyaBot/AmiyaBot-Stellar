"""``core.util.threadPool`` 兼容垫片。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from functools import partial
from typing import Any


async def run_in_thread_pool(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """在默认线程池执行同步阻塞函数。"""
    call = partial(func, *args, **kwargs) if kwargs else partial(func, *args)
    return await asyncio.to_thread(call)


__all__ = ["run_in_thread_pool"]
