"""``amiyabot.builtin.messageChain.element`` 兼容垫片。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class Text:
    content: str = ""


@dataclass
class Image:
    target: Any = None
    url: str | None = None


@dataclass
class At:
    user: str | None = None


@dataclass
class Html:
    path: str = ""
    data: Any = None


class ChainBuilder:
    pass


class InlineKeyboard:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.rows: list[Any] = []

    def row(self, *args: Any, **kwargs: Any) -> InlineKeyboard:
        return self


__all__ = ["At", "ChainBuilder", "Html", "Image", "InlineKeyboard", "Text"]
