"""角色提示词加载。

角色文本外置在 ``amiya.md``，便于不改代码就能调整语气；打包进 wheel 后仍可读取。
加载失败时退化为 ``FALLBACK_PERSONA``，保证 Agent 不会因为缺一份文本而崩掉。
"""

from __future__ import annotations

from importlib import resources

# 角色文本缺失时的兜底（保持「阿米娅」这一层身份，避免退化成无个性的助手）
FALLBACK_PERSONA = (
    "你是阿米娅，罗德岛的公开领袖，正在通过终端和博士说话。"
    "语气温和而坚定，称呼对方为「博士」，句子简短，不说网络流行语。"
    "被叫「兔兔」「小兔子」时语气可以软一点、甜一点，不用害羞；"
    "被叫「驴」时要明确表示不喜欢。"
)

_PERSONA_FILE = "amiya.md"
_cache: str | None = None


def load_persona() -> str:
    """读取角色提示词（带进程内缓存）。"""
    global _cache
    if _cache is None:
        text = ""
        try:
            text = (
                resources.files("stellar.persona")
                .joinpath(_PERSONA_FILE)
                .read_text(encoding="utf-8")
                .strip()
            )
        except (FileNotFoundError, ModuleNotFoundError, OSError):
            text = ""
        _cache = text or FALLBACK_PERSONA
    return _cache


def clear_persona_cache() -> None:
    """清空缓存（测试或热更新角色文本时使用）。"""
    global _cache
    _cache = None


__all__ = ["FALLBACK_PERSONA", "clear_persona_cache", "load_persona"]
