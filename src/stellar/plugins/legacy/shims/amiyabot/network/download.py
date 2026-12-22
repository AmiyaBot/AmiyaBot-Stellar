"""``amiyabot.network.download`` 兼容垫片。"""

from __future__ import annotations

import asyncio
import urllib.request
from pathlib import Path
from typing import Any


def download_sync(url: str, path: str | Path | None = None, timeout: float = 30.0, **kwargs: Any) -> bytes | None:
    req = urllib.request.Request(url, headers=dict(kwargs.get("headers") or {}))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
    if path is not None:
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    return data


async def download_async(
    url: str,
    path: str | Path | None = None,
    timeout: float = 30.0,
    **kwargs: Any,
) -> bytes | None:
    try:
        return await asyncio.to_thread(download_sync, url, path, timeout, **kwargs)
    except Exception:
        return None


__all__ = ["download_async", "download_sync"]
