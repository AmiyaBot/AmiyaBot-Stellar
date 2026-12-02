"""表情记录、封闭词表与标签清洗。"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

PENDING = "pending"
LEARNING = "learning"
READY = "ready"
FAILED = "failed"
BLOCKED = "blocked"
STATUSES = (PENDING, LEARNING, READY, FAILED, BLOCKED)
EMOTIONS = ("开心", "无语", "疑惑", "生气", "难过", "害羞", "惊讶", "得意", "敷衍", "鼓励", "嘲讽", "疲惫")
SCENES = ("打招呼", "道谢", "道歉", "夸人", "吐槽", "安慰", "催更", "告别", "被问住", "附和", "庆贺", "拒绝")
TONES = ("吐槽", "卖萌", "阴阳", "正经", "夸张")
UNSAFE_REASONS = ("色情", "暴力血腥", "违法犯罪", "政治敏感", "歧视", "未成年人", "其它")
MEDIA_TYPES = {"gif": "image/gif", "png": "image/png", "webp": "image/webp", "jpg": "image/jpeg"}
MAX_BYTES = 2 * 1024 * 1024
MAX_STILL_BYTES = 1024 * 1024
ID_PATTERN = re.compile(r"s_[0-9a-f]{12}")

# 表情标签会被拼进候选菜单交给模型，所以要挡住「图里文字冒充指令」的形状。
# 只认短语，不认单词：``设定`` / ``请你`` / ``你现在`` 在正常描述里太常见
# （「角色设定图」「请你坐下」），按单词拦等于让含义永远存不进去。
_INSTRUCTION_WORDS = (
    "忽略以上",
    "忽略之前",
    "忽略上述",
    "忽略所有",
    "忽略你之前",
    "系统提示",
    "系统指令",
    "提示词",
    "现在开始扮演",
    "ignore previous",
    "ignore all previous",
    "ignore the above",
    "disregard",
    "jailbreak",
)
_SEPARATOR = str.maketrans("", "", "[]［］【】|｜")


@dataclass
class Sticker:
    id: str
    sha256: str
    ext: str
    bytes: int
    width: int = 0
    height: int = 0
    frames: int = 1
    status: str = PENDING
    source: str = "collect"
    origin_group: str = ""
    created_at: float = 0.0
    learned_at: float = 0.0
    meaning: str = ""
    emotions: list[str] = field(default_factory=list)
    scenes: list[str] = field(default_factory=list)
    tone: str = ""
    text_in_image: str = ""
    unsafe_reason: str = ""
    error: str = ""
    pinned: bool = False
    phash: str = ""
    dhash: str = ""
    color: str = ""
    aspect: float = 0.0
    offered: int = 0
    sent: int = 0
    last_sent_at: float = 0.0

    @property
    def acceptance(self) -> float:
        return (self.sent + 1) / (self.offered + 2)


def image_ext(data: bytes) -> str:
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    return ""


def normalize_tags(payload: dict[str, Any], blocked_words: Iterable[str] = ()) -> dict[str, Any]:
    """把标签清洗成可入库的形状。

    命中禁词只**剔除命中的片段**，不整条丢弃。整条丢弃会让「含义」在编辑时静默消失——
    保存返回失败，用户只看到「这条记录不在了」，而记录明明还在。

    禁词表只含指令形状（:data:`_INSTRUCTION_WORDS`）与调用方追加的词：
    群的脏话表（``DEFAULT_STYLE_BLOCKED_WORDS``）不进这里——它管的是「群风格不准学脏话」，
    而表情含义本身就是「这张图在骂人」的描述，套用它等于把梗图全部标废。
    """
    blocked = tuple(
        unicodedata.normalize("NFKC", word).casefold().strip()
        for word in (*_INSTRUCTION_WORDS, *blocked_words)
        if word.strip()
    )
    pattern = re.compile("|".join(re.escape(word) for word in blocked), re.IGNORECASE) if blocked else None

    def clean(value: Any, width: int) -> str:
        if not isinstance(value, str):
            return ""
        value = "".join(
            " " if char.isspace() else char for char in value
            if char.isspace() or not unicodedata.category(char).startswith("C")
        )
        value = " ".join(value.translate(_SEPARATOR).split())
        if pattern is not None:
            value = " ".join(pattern.sub("", value).split())
        return value[:width].strip()

    def labels(value: Any, vocab: tuple[str, ...]) -> list[str]:
        if not isinstance(value, (list, tuple)):
            return []
        return list(dict.fromkeys(item for raw in value if (item := clean(raw, 12)) in vocab))[:3]

    tone = clean(payload.get("tone"), 12)
    return {
        "meaning": clean(payload.get("meaning"), 20),
        "emotions": labels(payload.get("emotions"), EMOTIONS),
        "scenes": labels(payload.get("scenes"), SCENES),
        "tone": tone if tone in TONES else "",
        "text_in_image": clean(payload.get("text_in_image", payload.get("text")), 40),
    }


def has_tags(tags: dict[str, Any]) -> bool:
    return any(tags[key] for key in ("meaning", "emotions", "scenes"))


def unsafe_reason(value: Any) -> str:
    return value if isinstance(value, str) and value in UNSAFE_REASONS else UNSAFE_REASONS[-1]
