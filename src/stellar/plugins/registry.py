"""插件记录、优先级排序与本地依赖（Requirement）校验。"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from stellar.core.contracts import PluginInfo


@dataclass
class PluginRecord:
    """插件管理器内部持有的完整记录。"""

    info: PluginInfo
    instance: Any = None
    slug: str = ""
    dir_path: Path | None = None
    package_path: Path | None = None
    load_order: int = 0
    source: str = ""


def _version_tokens(version: str) -> tuple[tuple[int, int | str], ...]:
    tokens: list[tuple[int, int | str]] = []
    for part in re.findall(r"\d+|[a-zA-Z]+", (version or "").strip()):
        if part.isdigit():
            tokens.append((0, int(part)))
        else:
            tokens.append((1, part.lower()))
    return tuple(tokens)


def compare_versions(left: str, right: str) -> int:
    """比较版本号：``left > right`` 返回 1，相等返回 0，``left < right`` 返回 -1。"""
    a = _version_tokens(left)
    b = _version_tokens(right)
    length = max(len(a), len(b))
    for idx in range(length):
        va = a[idx] if idx < len(a) else (0, 0)
        vb = b[idx] if idx < len(b) else (0, 0)
        if va == vb:
            continue
        if va[0] != vb[0]:
            return 1 if va[0] < vb[0] else -1
        return 1 if va[1] > vb[1] else -1  # type: ignore[operator]
    return 0


class PluginRegistry:
    """维护已发现插件的集合与排序视图。"""

    def __init__(self) -> None:
        self._records: list[PluginRecord] = []

    @property
    def records(self) -> list[PluginRecord]:
        return list(self._records)

    def replace(self, records: Iterable[PluginRecord]) -> None:
        self._records = list(records)

    def get(self, plugin_id: str) -> PluginRecord | None:
        for rec in self._records:
            if rec.info.plugin_id == plugin_id and rec.info.state != "failed":
                return rec
        for rec in self._records:
            if rec.info.plugin_id == plugin_id:
                return rec
        return None

    def active_ids(self) -> set[str]:
        return {
            rec.info.plugin_id
            for rec in self._records
            if rec.info.plugin_id and rec.info.error != "duplicate plugin_id"
        }

    def sorted_infos(self) -> list[PluginInfo]:
        ordered = sorted(
            self._records,
            key=lambda rec: (-rec.info.priority, rec.info.name.lower(), rec.info.plugin_id, rec.load_order),
        )
        return [rec.info for rec in ordered]

    def loaded_records(self) -> list[PluginRecord]:
        loaded = [rec for rec in self._records if rec.info.state == "loaded"]
        return sorted(loaded, key=lambda rec: (-rec.info.priority, rec.load_order))

    @staticmethod
    def check_requirements(requirements: Any, loaded_versions: dict[str, str]) -> str:
        """只在本地已加载集合内做版本校验；返回空串表示全部满足。"""
        if not requirements:
            return ""
        for req in requirements:
            req_id = str(getattr(req, "plugin_id", "") or "").strip()
            if not req_id:
                continue
            req_ver = str(getattr(req, "version", "") or "").strip()
            actual = loaded_versions.get(req_id)
            if actual is None:
                return f"缺少依赖插件：{req_id}" + (f" (>={req_ver})" if req_ver else "")
            if req_ver and compare_versions(actual, req_ver) < 0:
                return f"依赖插件 {req_id} 版本过低（需要 >={req_ver}，当前 {actual}）"
        return ""


__all__ = ["PluginRecord", "PluginRegistry", "compare_versions"]
