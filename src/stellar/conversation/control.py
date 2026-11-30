"""群级控制：让群友能当场让它闭嘴，而不是去改配置重启。

为什么单独成模块：静默期要同时被两条链路查到——主链路（@ / 叫名字）与旁听链路。
放进 ``ambient.py`` 会让「@ 也不许回」这种跨层规则藏在旁听模块里；
放进 ``config`` 又不对：配置是一次性设定，静默是群友当场下的、会过期的指令。

纯内存、按群、可注入时钟，因此可以离线测试。
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable

# 命中即静默。都是「短句里出现就没人会误解」的词：
# 判定只在被 @（或叫名字）时进行，且长度受限，所以不需要更复杂的语法分析。
_SILENCE_WORDS = (
    "闭嘴",
    "闭麦",
    "别说话",
    "别讲了",
    "别说了",
    "安静点",
    "安静一下",
    "安静会",
    "别吵",
    "消停",
    "shut up",
    "别bb",
)
# 解除词：静默期内被点名时，这些词让它提前恢复；
# 其他 @ 内容同样会解除（叫到名字必须答），这里只是让日志更好读。
_RESUME_WORDS = ("说话", "出来", "醒醒", "别装死", "解禁", "可以说了")

# 指令的长度上限：正常讨论里「他一开口我就想让他闭嘴」这种长句不该触发。
# 8 字覆盖「闭嘴吧你」「能不能安静点」「你先闭嘴行不行」，又挡得住带主语的吐槽。
_COMMAND_MAX_CHARS = 8

# 去掉空白与标点后再比对：「闭嘴！」「闭 嘴」「闭嘴吧。」
_PUNCT_RE = re.compile(r"[\s\W_]+", re.UNICODE)


def _normalize(text: str) -> str:
    return _PUNCT_RE.sub("", (text or "").lower())


def detect_silence_command(text: str) -> bool:
    """是不是一句「闭嘴」指令（调用方只在被 @ / 叫名字时才该问这个问题）。"""
    body = _normalize(text)
    if not body or len(body) > _COMMAND_MAX_CHARS:
        return False
    return any(word.replace(" ", "") in body for word in _SILENCE_WORDS)


def detect_resume_command(text: str) -> bool:
    """是不是一句「可以说了」——只用于日志区分，不影响是否解除。"""
    body = _normalize(text)
    if not body or len(body) > _COMMAND_MAX_CHARS:
        return False
    return any(word in body for word in _RESUME_WORDS)


class GroupControl:
    """按群的静默期（纯内存，进程重启即丢）。

    重启就忘是有意的：静默是「当下这个群的临时状态」，不是配置。
    真要长期安静，应该改 ``ambient.enabled`` 并重启。
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._until: dict[str, float] = {}

    def silence(self, group_id: str, seconds: float) -> float:
        """写入（或延长）静默期，返回解禁时刻。

        重复命中取**较晚**的那个：连说两次「闭嘴」应该更久，而不是被第二次重置成 15 分钟。
        """
        if not group_id:
            return 0.0
        until = self._clock() + max(1.0, float(seconds))
        until = max(until, self._until.get(group_id, 0.0))
        self._until[group_id] = until
        return until

    def resume(self, group_id: str) -> bool:
        """解除静默；本来就没静默返回 ``False``。"""
        return self._until.pop(group_id, None) is not None

    def silenced(self, group_id: str) -> bool:
        """当前是否静默中（过期即自动清理）。"""
        until = self._until.get(group_id)
        if until is None:
            return False
        if self._clock() >= until:
            self._until.pop(group_id, None)
            return False
        return True

    def remaining(self, group_id: str) -> float:
        """还剩多少秒（没静默返回 0）。"""
        until = self._until.get(group_id)
        if until is None:
            return 0.0
        return max(0.0, until - self._clock())


__all__ = [
    "GroupControl",
    "detect_resume_command",
    "detect_silence_command",
]
