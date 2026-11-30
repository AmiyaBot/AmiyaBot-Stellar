"""AmiyaBot-Stellar：QQ 群机器人本体——收消息、跑 Agent 循环、发消息。

领域知识来自外部 MCP，推理来自大模型；本体不内置业务知识。

本模块刻意不 import 任何第三方依赖（含 QQ 框架、MCP SDK、LLM SDK），
以便 ``import stellar`` 在最小环境下也能成功，避免重依赖的导入副作用。
"""

from __future__ import annotations

__version__ = "0.1.0"
__all__ = ["__version__"]
