"""分群配置：把「这个群想要什么」从全局配置里分出来。

``config.yaml`` 的 ``ambient`` 段是**全局默认**；``data/group-config/<hash>.json``
只记录某群**显式改过**的字段。生效顺序：内置默认 → ``config.yaml`` → 该群覆盖，
私聊与频道直接用全局值。删掉一个字段就回到继承，不需要写「等于默认值」。

为什么要按群：每个群对机器人插话的容忍度差得很远。全局只该定一个保守的基线，
热闹群想更安静、冷清群想更主动，都发生在群这一层。

文件用 ``sha256(group_openid)[:16]`` 命名：openid 本身是群标识，不该出现在目录名里；
文件内容保留完整 openid，否则控制台只看到哈希，认不出是哪个群。
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from stellar.config.loader import check_ambient
from stellar.config.models import AmbientConfig

# 可按群覆盖的 ``ambient`` 字段。这里列的是「一个群能有自己想法」的部分：
# 开口频率、时机、阈值、语气长度，以及它在这个群里的称呼。
# 全局专属：``dir`` / ``persist``（落盘位置在装配时绑定）、``window_size``
# （旁听窗口是缓冲实例的容量）、``max_groups``（状态表上限是进程级的）。
GROUP_AMBIENT_FIELDS: tuple[str, ...] = (
    "enabled",
    "observe_only",
    "quiet_gap_s",
    "min_window_messages",
    "cooldown_s",
    "quota_per_hour",
    "quota_per_day",
    "quiet_hours",
    "silence_s",
    "join_confidence",
    "addressed_confidence",
    "cold_window_s",
    "cold_decay_ratio",
    "willingness_floor",
    "max_speak_ratio",
    "ratio_window_s",
    "ratio_min_messages",
    "max_reply_chain",
    "reply_min_gap_s",
    "reply_window_s",
    "reply_max_chars",
    "image_window",
    "max_images",
    "budget_s",
    "context_window_s",
    "context_chars",
    "suppress_multi_party",
    "multi_party_gap_s",
    "judge_enabled",
    "judge_min_score",
    "judge_max_score",
    "judge_timeout_s",
    "names",
)

GROUP_AMBIENT_FIELD_SET = frozenset(GROUP_AMBIENT_FIELDS)

# 默认目录跟着 ``ambient.dir`` 走：同一个 data 卷下另开一个子目录，
# 容器重建镜像时不会跟着丢。
GROUP_CONFIG_DIRNAME = "group-config"


class GroupConfigError(ValueError):
    """提交的分群覆盖不合法（未知字段或值非法）。"""


def group_config_root(ambient_dir: str) -> Path:
    """``data/ambient`` → ``data/group-config``；空值按默认布局处理。"""
    base = Path(ambient_dir or "data/ambient").parent
    return base / GROUP_CONFIG_DIRNAME


def group_file_stem(group_id: str) -> str:
    """群标识 → 文件名（稳定、不可逆、不含 openid）。"""
    return hashlib.sha256(group_id.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class GroupOverride:
    """一个群的覆盖集合；空 ``ambient`` 表示没有覆盖（等价于没有文件）。"""

    group: str
    ambient: dict[str, Any] = field(default_factory=dict)
    updated_at: float = 0.0

    @property
    def empty(self) -> bool:
        return not self.ambient


class GroupConfigStore:
    """按群覆盖的读写与合并。

    运行期与配置台共用同一个实例：配置台写盘后这里立即改内存，机器人下一轮
    判定就用新值，不需要重启；热重载改的是全局 ``AmbientConfig`` 对象引用，
    ``ambient_for`` 每次合并都读当前值，所以全局改动同样即时生效。
    """

    def __init__(self, root: Path | str, default: AmbientConfig) -> None:
        self._root = Path(root)
        self._default = default
        self._lock = threading.RLock()
        self._items: dict[str, GroupOverride] = {}
        self._error = ""
        self.reload()

    # ------------------------------------------------------------------ 读

    @property
    def root(self) -> Path:
        return self._root

    @property
    def error(self) -> str:
        """扫描目录时的全局性失败（权限、目录不是目录）；空串表示正常。"""
        return self._error

    def reload(self) -> None:
        """重新扫目录；坏文件跳过，坏字段单独丢弃，不能让一个群的手滑拖垮启动。"""
        items: dict[str, GroupOverride] = {}
        error = ""
        if self._root.exists() and not self._root.is_dir():
            error = f"分群配置路径不是目录：{self._root}"
        elif self._root.is_dir():
            for path in sorted(self._root.glob("*.json")):
                entry = _read_file(path)
                if entry is None:
                    continue
                clean = self._sanitize(entry.ambient)
                if clean:
                    items[entry.group] = GroupOverride(group=entry.group, ambient=clean, updated_at=entry.updated_at)
        with self._lock:
            self._items = items
            self._error = error

    def _sanitize(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        """把文件里的值归一成运行时能直接用的形状。

        文件可能是手改的：类型错、值域外的都丢掉，只保留能通过校验的字段。
        丢掉单个字段比丢掉整个群温和——其余覆盖仍然生效。
        """
        clean: dict[str, Any] = {}
        for key, value in raw.items():
            try:
                merged = AmbientConfig.model_validate({**self._default.model_dump(), key: value})
            except ValidationError:
                continue
            clean[key] = getattr(merged, key)

        merged = AmbientConfig.model_validate({**self._default.model_dump(), **clean})
        bad = {
            issue.split("：", 1)[0].rsplit(".", 1)[-1]
            for issue in check_ambient(merged)
        }
        return {key: value for key, value in clean.items() if key not in bad}

    def groups(self) -> list[str]:
        """有覆盖文件的群标识（已排序，便于控制台稳定展示）。"""
        with self._lock:
            return sorted(self._items)

    def override(self, group_id: str) -> dict[str, Any]:
        """该群显式覆盖的字段；没有覆盖返回空表（调用方不要改返回值）。"""
        with self._lock:
            item = self._items.get(str(group_id or "").strip())
            return dict(item.ambient) if item is not None else {}

    def ambient_for(self, group_id: str) -> AmbientConfig:
        """该群真正生效的接话参数；没有覆盖时直接返回全局对象本身。

        返回全局对象而不是副本：热重载是原地改字段，直接复用引用才不需要额外的
        失效通知。有覆盖时才 ``model_copy``，只做浅合并、不重新校验——写入时已经
        校验并归一化过，运行期再做一遍是白花时间。
        """
        overrides = self.override(group_id)
        if not overrides:
            return self._default
        return self._default.model_copy(update=overrides)

    # ------------------------------------------------------------------ 写

    def save_ambient(self, group_id: str, values: Mapping[str, Any]) -> dict[str, Any]:
        """整份替换某群的覆盖集合；返回落盘后的显式字段。

        ``values`` 里没出现的字段就是「继承全局」。空表等价于删除覆盖文件。
        """
        target = str(group_id or "").strip()
        if not target:
            raise GroupConfigError("缺少群标识")
        if not isinstance(values, Mapping):
            raise GroupConfigError("覆盖内容应当是字段表")

        submitted = dict(values)
        unknown = sorted(set(submitted) - GROUP_AMBIENT_FIELD_SET)
        if unknown:
            raise GroupConfigError(f"不能按群覆盖的字段：{', '.join(unknown)}")

        try:
            merged = AmbientConfig.model_validate({**self._default.model_dump(), **submitted})
        except ValidationError as exc:
            first = exc.errors()[0] if exc.errors() else {}
            where = ".".join(str(part) for part in (first.get("loc") or ()))
            message = str(first.get("msg") or "取值非法")
            raise GroupConfigError(f"{where}：{message}" if where else message) from exc

        # 与启动期同一套值域：分群覆盖合并后要交给运行时，规则不能比全局松
        issues = check_ambient(merged)
        if issues:
            raise GroupConfigError(issues[0])

        # 存归一化后的值（``quiet_hours`` 这类会被校验器改写），而不是提交的原文
        clean = {key: getattr(merged, key) for key in submitted}
        entry = GroupOverride(group=target, ambient=clean, updated_at=time.time())
        with self._lock:
            if entry.empty:
                self._remove_file(target)
                self._items.pop(target, None)
            else:
                self._write_file(entry)
                self._items[target] = entry
        return dict(clean)

    def clear(self, group_id: str) -> bool:
        """删掉该群的全部覆盖；返回是否真的删了东西。"""
        target = str(group_id or "").strip()
        with self._lock:
            existed = target in self._items or self._path(target).exists()
            self._remove_file(target)
            self._items.pop(target, None)
        return existed

    # ------------------------------------------------------------------ 落盘

    def _path(self, group_id: str) -> Path:
        return self._root / f"{group_file_stem(group_id)}.json"

    def _write_file(self, entry: GroupOverride) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        payload = {
            "group": entry.group,
            "ambient": entry.ambient,
            "updated_at": round(entry.updated_at, 3),
        }
        body = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        target = self._path(entry.group)
        # 先写临时文件再 rename：进程被杀在半路时，旧文件仍然完整可读
        handle, temp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(self._root), text=True)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(body)
            os.chmod(temp_name, 0o600)
            os.replace(temp_name, target)
        except OSError:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise

    def _remove_file(self, group_id: str) -> None:
        try:
            self._path(group_id).unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass


def _read_file(path: Path) -> GroupOverride | None:
    """读一个覆盖文件；坏文件返回 ``None``，一个群写坏不该影响别的群。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    group = str(data.get("group") or "").strip()
    raw = data.get("ambient")
    if not group or not isinstance(raw, dict):
        return None
    # 手改出来的键也要挡住：合并进运行期配置的对象必须只含已声明字段
    clean = {key: value for key, value in raw.items() if key in GROUP_AMBIENT_FIELD_SET}
    updated = data.get("updated_at")
    return GroupOverride(
        group=group,
        ambient=clean,
        updated_at=float(updated) if isinstance(updated, int | float) else path.stat().st_mtime,
    )


def ambient_fields(values: Sequence[str] | None = None) -> list[str]:
    """可覆盖字段的显式清单（测试与配置台共用一处定义）。"""
    if values is None:
        return list(GROUP_AMBIENT_FIELDS)
    return [item for item in values if item in GROUP_AMBIENT_FIELD_SET]


__all__ = [
    "GROUP_AMBIENT_FIELDS",
    "GROUP_AMBIENT_FIELD_SET",
    "GROUP_CONFIG_DIRNAME",
    "GroupConfigError",
    "GroupConfigStore",
    "GroupOverride",
    "ambient_fields",
    "group_config_root",
    "group_file_stem",
]
