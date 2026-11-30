"""角色层：阿米娅的人设提示词（外置文本 + 加载器）。

角色文本属于「表现层」，与事实约束、工具流程解耦：
- 人设决定**怎么说话**；
- ``agent.prompt`` 的约束块决定**说什么、不许说什么**。
"""

from stellar.persona.loader import FALLBACK_PERSONA, clear_persona_cache, load_persona

__all__ = ["FALLBACK_PERSONA", "clear_persona_cache", "load_persona"]
