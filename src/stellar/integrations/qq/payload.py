"""QQ 事件体归一化：把框架 API 的返回值变成 ``dict``。

单独成模块：这段兼容逻辑被 ``state.py`` 与 ``gateway.py`` 共用，
放在任何一个调用方里都会让另一个反向依赖（兼容原因见 :func:`payload_dict`）。
"""

from __future__ import annotations

import json
from typing import Any


def payload_dict(raw: Any) -> dict[str, Any] | None:
    """把 ``QQGroupAPI`` 的返回值归一成 dict，失败返回 ``None``。

    ``amiyautils.httpRequestsUtils.Response`` 是 **``str`` 的子类**，
    解析结果挂在 ``.json`` **property**（不是方法）上。所以：

    - ``isinstance(raw, dict)`` 永远为 False（它其实是 str）；
    - ``raw.json()`` 会 ``TypeError: 'dict' object is not callable``。

    这里同时兼容三种形态：dict（测试假实现）、``Response``（读 ``.json`` 属性）、
    纯 JSON 字符串（其它封装的返回值）。
    """
    if isinstance(raw, dict):
        return raw

    parsed = getattr(raw, "json", None)
    if isinstance(parsed, dict):
        return parsed

    if isinstance(raw, str):
        try:
            decoded = json.loads(raw)
        except ValueError:
            return None
        return decoded if isinstance(decoded, dict) else None
    return None


__all__ = ["payload_dict"]
