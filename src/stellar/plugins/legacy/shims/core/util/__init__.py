"""``core.util`` 兼容垫片：常用工具函数与线程池封装。"""

from __future__ import annotations

import datetime
import os
import random
import re
import time
from collections.abc import Iterable, Sequence
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import yaml

from stellar.plugins.legacy.config import merge_dict
from stellar.plugins.legacy.shims.core.util.threadPool import run_in_thread_pool

_PUNCTUATION_RE = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)
_XML_TAG_RE = re.compile(r"<[^>]+>")
_FULL_DATE_RE = re.compile(r"(\d{4})\s*[-/年.]\s*(\d{1,2})\s*[-/月.]\s*(\d{1,2})日?")
_MONTH_DAY_RE = re.compile(r"(\d{1,2})\s*[-/月.]\s*(\d{1,2})日?")
_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2,
    "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}


class AttrDict(dict[str, Any]):
    """支持属性访问的字典。"""

    def __getattr__(self, key: str) -> Any:
        try:
            value = self[key]
        except KeyError as exc:
            raise AttributeError(key) from exc
        if isinstance(value, dict) and not isinstance(value, AttrDict):
            value = AttrDict(value)
            self[key] = value
        return value

    def __setattr__(self, key: str, value: Any) -> None:
        self[key] = value


def attrdict(data: dict[str, Any]) -> AttrDict:
    return AttrDict(data)


attridict = attrdict


def read_yaml(path: str | Path, *, _dict: bool = False) -> Any:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, dict) and not _dict:
        return AttrDict(raw)
    return raw


def create_dir(path: str | Path, is_file: bool = False) -> str:
    target = Path(path)
    directory = target.parent if is_file else target
    os.makedirs(directory, exist_ok=True)
    return str(target)


class TimeRecorder:
    def __init__(self) -> None:
        self._start = time.monotonic()

    def rec(self, millisecond: bool = False) -> float:
        elapsed = time.monotonic() - self._start
        return round(elapsed * 1000, 2) if millisecond else round(elapsed, 2)

    def total(self) -> float:
        return self.rec(millisecond=False)


def singleton(cls: type[Any]) -> Any:
    instances: dict[type[Any], Any] = {}

    def _get(*args: Any, **kwargs: Any) -> Any:
        if cls not in instances:
            instances[cls] = cls(*args, **kwargs)
        return instances[cls]

    return _get


def remove_punctuation(text: str) -> str:
    return _PUNCTUATION_RE.sub("", text or "")


def remove_xml_tag(text: str) -> str:
    return _XML_TAG_RE.sub("", text or "")


def sorted_dict(data: dict[Any, Any], *args: Any, **kwargs: Any) -> dict[Any, Any]:
    return dict(sorted(data.items(), *args, **kwargs))


def integer(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def any_match(source: str, targets: Iterable[str]) -> bool:
    return any(item in source for item in targets)


def all_match(source: str, targets: Iterable[str]) -> bool:
    return all(item in source for item in targets)


def find_most_similar(target: str, items: Sequence[str], *, min_rate: float = 0.0) -> str:
    best = ""
    best_score = min_rate
    for item in items:
        score = SequenceMatcher(None, target, item).ratio()
        if score > best_score:
            best_score = score
            best = item
    return best


def get_index_from_text(text: str, items: Sequence[str]) -> int:
    for idx, item in enumerate(items):
        if item in text:
            return idx
    return -1


def insert_empty(text: str, max_len: int, *, half: bool = False) -> str:
    pad = " " if half else "　"
    return f"{text}{pad * max(0, max_len - len(text))}"


def snake_case_to_pascal_case(name: str) -> str:
    return "".join(part.capitalize() for part in (name or "").split("_") if part)


def is_contain_digit(text: str) -> bool:
    return any(ch.isdigit() or ch in _CN_DIGITS or ch in _CN_UNITS for ch in (text or ""))


def chinese_to_digits(text: str) -> int:
    raw = (text or "").strip()
    if raw.isdigit():
        return int(raw)
    total = 0
    current = 0
    for ch in raw:
        if ch in _CN_DIGITS:
            current = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            total += (current or 1) * unit
            current = 0
    return total + current


def check_file_content(path: str | Path) -> str:
    target = Path(path)
    return target.read_text(encoding="utf-8") if target.is_file() else ""


def random_pop(items: list[Any]) -> Any:
    if not items:
        return None
    return items.pop(random.randrange(len(items)))


def check_sentence_by_re(sentence: str, words: Iterable[str], names: Iterable[str] = ()) -> bool:
    return any(w in sentence for w in words) and (not names or any(n in sentence for n in names))


def extract_time(text: str) -> list[time.struct_time]:
    source = (text or "").strip()
    if not source:
        return []
    results: list[time.struct_time] = []
    for match in _FULL_DATE_RE.finditer(source):
        y, m, d = int(match.group(1)), int(match.group(2)), int(match.group(3))
        try:
            results.append(datetime.date(y, m, d).timetuple())
        except ValueError:
            continue
    if results:
        return results
    now_year = datetime.date.today().year
    for match in _MONTH_DAY_RE.finditer(source):
        m, d = int(match.group(1)), int(match.group(2))
        try:
            results.append(datetime.date(now_year, m, d).timetuple())
        except ValueError:
            continue
    return results


__all__ = [
    "AttrDict",
    "TimeRecorder",
    "all_match",
    "any_match",
    "attrdict",
    "attridict",
    "check_file_content",
    "check_sentence_by_re",
    "chinese_to_digits",
    "create_dir",
    "extract_time",
    "find_most_similar",
    "get_index_from_text",
    "insert_empty",
    "integer",
    "is_contain_digit",
    "merge_dict",
    "random_pop",
    "read_yaml",
    "remove_punctuation",
    "remove_xml_tag",
    "run_in_thread_pool",
    "singleton",
    "snake_case_to_pascal_case",
    "sorted_dict",
]
