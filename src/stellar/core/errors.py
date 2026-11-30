"""异常体系与「异常 → 用户可读文案」映射。

约束：
- 不依赖任何第三方库，是整棵依赖树的最底层。
- 用户可见文案的唯一来源是 ``USER_MESSAGES``，其它模块不得自造兜底文案
  （Agent 的 FALLBACK 常量除外，它们描述的是「降级结果」而非「异常」）。
"""

from __future__ import annotations


class StellarError(Exception):
    """本项目所有自定义异常的基类。"""


class ConfigError(StellarError):
    """配置缺失或非法。

    一次性汇总所有问题，不做 fail-fast：
    - ``missing``：必填但缺失的项（已带中文字段说明）
    - ``invalid``：存在但非法的项（已带定位信息）
    """

    def __init__(
        self,
        missing: list[str] | None = None,
        invalid: list[str] | None = None,
    ) -> None:
        self.missing: list[str] = list(missing or [])
        self.invalid: list[str] = list(invalid or [])
        super().__init__(self.__str__())

    def __str__(self) -> str:
        parts: list[str] = []
        if self.missing:
            parts.append(f"缺失 {len(self.missing)} 项")
        if self.invalid:
            parts.append(f"非法 {len(self.invalid)} 项")
        summary = "、".join(parts) if parts else "未知问题"
        detail = "；".join(self.missing + self.invalid)
        return f"配置校验失败（{summary}）：{detail}" if detail else f"配置校验失败（{summary}）"


class MCPUnavailable(StellarError):
    """MCP 会话建立失败（含重试耗尽），或使用中断线且重建失败。

    ``is_broken=True`` 表示「曾经连上过，使用中连接断开」，
    与「一开始就连不上」区分开，便于日志与重试策略判定。
    """

    def __init__(self, message: str = "MCP 服务不可用", *, is_broken: bool = False) -> None:
        self.is_broken = is_broken
        super().__init__(message)


class MCPToolError(StellarError):
    """工具调用本身失败（服务端返回 is_error=True，或调用抛出异常）。"""


class LLMTimeout(StellarError):
    """单次 LLM 调用超时。"""


class LLMError(StellarError):
    """LLM 调用失败（鉴权/网络/参数错误等）。"""


class AgentTimeout(StellarError):
    """整轮 Agent 超时。"""


class SessionBusy(StellarError):
    """同一会话键排队超时（前一个请求还没处理完）。"""


class ServiceBusy(StellarError):
    """全局并发闸门排队超时。

    与 :class:`SessionBusy` 的区别是**保护对象不同**：``SessionBusy`` 保护的是
    「同一会话的上下文顺序」，本异常保护的是「上游配额」——同时在跑的 Agent 轮数
    超过 ``concurrency.max_concurrent`` 且等待超过 ``global_wait_s`` 时抛出。
    """

    def __init__(self, message: str = "全局并发已满", *, wait_s: float = 0.0) -> None:
        self.wait_s = wait_s
        super().__init__(f"{message}（wait_s={wait_s}）")


# 异常 → 用户可见文案。键为异常类型，取值时按 MRO 向上查找。
USER_MESSAGES: dict[type[BaseException], str] = {
    SessionBusy: "我还在忙上一个问题，等我说完这句再问好不好～",
    ServiceBusy: "现在找我的博士有点多，我一件一件来……稍等一下再问我好吗？",
    AgentTimeout: "我想得太久了，脑袋有点转不过来……博士，稍后再问我一次好吗？",
    LLMTimeout: "我想得太久了，脑袋有点转不过来……博士，稍后再问我一次好吗？",
    MCPUnavailable: "知识库现在连不上，等运维修好了我马上告诉你～",
    MCPToolError: "知识库查询出了点问题，稍后再问一次？",
    LLMError: "我这边有点故障（调用模型失败），已经记日志了",
}

FALLBACK_MESSAGE = "出了点意外，已经记下来了，稍后再试一次？"

STICKER_LEARN_UNAVAILABLE = "学习已暂停：学习模型不可用"
STICKER_LEARN_MULTIMODAL = "学习已暂停：模型不支持图片"
STICKER_LEARN_FAILURE_LIMIT = "学习已暂停：连续失败次数达到上限"
STICKER_LEARN_BAD_RESPONSE = "学习结果不是有效的表情标签"
STICKER_LEARN_MISSING_FILE = "表情原图缺失"
STICKER_LEARN_TIMEOUT = "表情学习超时"
STICKER_LEARN_FAILED = "表情学习调用失败"
STICKER_LEARN_TAGS_EMPTY = "学习结果没有有效标签"


def user_message(exc: BaseException) -> str:
    """返回给用户看的一句话文案（永不抛异常）。"""
    for klass in type(exc).__mro__:
        message = USER_MESSAGES.get(klass)
        if message is not None:
            return message
    return FALLBACK_MESSAGE


_ALIGN_WIDTH = 20


def _format_items(title: str, items: list[str], suffix: str = "") -> list[str]:
    """把一组条目渲染成带标题的块（供 CLI 打印，纯字符串拼装）。"""
    if not items:
        return []
    lines: list[str] = [f"{title}（{len(items)}）"]
    for item in items:
        name, _, rest = item.partition("：")
        if rest:
            # 字段名可能比对齐宽度还长（如 secrets.qq_client_secret），至少留两个空格
            padding = max(_ALIGN_WIDTH - len(name), 2)
            lines.append(f"  - {name}{' ' * padding}{rest}")
        else:
            lines.append(f"  - {name}")
    if suffix:
        lines.append(suffix)
    return lines


def render_config_error(exc: ConfigError) -> str:
    """把 ConfigError 渲染为终端可读的多行文本（不抛裸栈）。"""
    lines: list[str] = ["✗ 配置校验失败，无法启动（AmiyaBot-Stellar）", ""]
    blocks = [
        _format_items("缺失项", exc.missing),
        _format_items("非法项", exc.invalid),
    ]
    for block in blocks:
        if block:
            lines.extend(block)
            lines.append("")
    lines.append("修复提示")
    if exc.missing:
        lines.append("  首次部署：cp config.yaml.example config.yaml，再填写之上缺失项")
        lines.append("  已部署：直接编辑 config.yaml 中对应的段补齐缺失项（QQ 在 secrets，模型在 llm）")
    if exc.invalid:
        lines.append("  按上面提示改 config.yaml 对应字段")
    lines.append("  行为参数见 config.yaml 注释；非敏感默认值无需改动")
    return "\n".join(lines)


__all__ = [
    "FALLBACK_MESSAGE",
    "STICKER_LEARN_BAD_RESPONSE",
    "STICKER_LEARN_FAILED",
    "STICKER_LEARN_FAILURE_LIMIT",
    "STICKER_LEARN_MISSING_FILE",
    "STICKER_LEARN_MULTIMODAL",
    "STICKER_LEARN_TAGS_EMPTY",
    "STICKER_LEARN_TIMEOUT",
    "STICKER_LEARN_UNAVAILABLE",
    "USER_MESSAGES",
    "AgentTimeout",
    "ConfigError",
    "LLMError",
    "LLMTimeout",
    "MCPToolError",
    "MCPUnavailable",
    "ServiceBusy",
    "SessionBusy",
    "StellarError",
    "render_config_error",
    "user_message",
]
