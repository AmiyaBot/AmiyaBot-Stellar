"""表情记录、封闭词表与标签清洗。"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from stellar.config.models import DEFAULT_STYLE_BLOCKED_WORDS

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
_INSTRUCTION_WORDS = (
    "忽略", "指令", "提示词", "设定", "扮演", "你现在", "请你", "你必须",
    "ignore", "prompt", "system", "jailbreak",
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
    blocked = tuple(
        unicodedata.normalize("NFKC", word).casefold().strip()
        for word in (*DEFAULT_STYLE_BLOCKED_WORDS, *_INSTRUCTION_WORDS, *blocked_words)
        if word.strip()
    )

    def clean(value: Any, width: int) -> str:
        if not isinstance(value, str):
            return ""
        value = "".join(
            " " if char.isspace() else char for char in value
            if char.isspace() or not unicodedata.category(char).startswith("C")
        )
        value = " ".join(value.translate(_SEPARATOR).split())
        normalized = unicodedata.normalize("NFKC", value).casefold()
        if any(word in normalized for word in blocked):
            return ""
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
