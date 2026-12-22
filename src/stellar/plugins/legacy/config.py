"""旧插件配置读写、版本合并与 JSON Schema 校验。"""

from __future__ import annotations

import copy
import json
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import yaml

from stellar.core.logging import get_logger
from stellar.plugins.package import atomic_write_bytes
from stellar.plugins.registry import compare_versions

_log = get_logger(stage="plugin")
_STORE_DIR: ContextVar[Path | None] = ContextVar("plugin_store_dir", default=None)
_PLUGIN_DIR: ContextVar[Path | None] = ContextVar("plugin_root_dir", default=None)


@contextmanager
def plugin_store_scope(store_dir: Path, plugin_dir: Path | None = None) -> Iterator[None]:
    """在加载或初始化插件期间绑定插件数据目录与插件源码根目录。"""
    t_store = _STORE_DIR.set(store_dir)
    t_dir = _PLUGIN_DIR.set(plugin_dir)
    try:
        yield
    finally:
        _PLUGIN_DIR.reset(t_dir)
        _STORE_DIR.reset(t_store)


def merge_dict(target: dict[str, Any], default: dict[str, Any]) -> dict[str, Any]:
    """把 ``default`` 中缺失的键递归补入 ``target``（不覆盖已有值）。"""
    for key, val in default.items():
        if key not in target:
            target[key] = copy.deepcopy(val)
        elif isinstance(target[key], dict) and isinstance(val, dict):
            merge_dict(target[key], val)
    return target


def _load_structured(source: Any, plugin_dir: Path | None) -> Any:
    if source is None:
        return None
    if callable(source):
        return source()
    if isinstance(source, (dict, list)):
        return copy.deepcopy(source)
    if isinstance(source, str):
        raw_path = Path(source)
        if not raw_path.is_absolute() and plugin_dir is not None:
            raw_path = plugin_dir / raw_path
        if raw_path.is_file():
            text = raw_path.read_text(encoding="utf-8")
            if raw_path.suffix.lower() == ".json":
                return json.loads(text)
            return yaml.safe_load(text)
        try:
            return json.loads(source)
        except json.JSONDecodeError:
            return yaml.safe_load(source)
    return source


def _validate_schema(value: Any, schema: Any) -> bool:
    if not schema or not isinstance(schema, dict):
        return True
    try:
        import jsonschema  # 懒导入：避免把可选三方库强制拉入启动期
    except ImportError:
        return True
    try:
        jsonschema.validate(instance=value, schema=schema)
        return True
    except Exception as exc:
        _log.warning(f"plugin config schema validation failed err={type(exc).__name__}: {exc}")
        return False


class PluginConfigStore:
    """管理单个旧插件的 ``data/plugins/config/<plugin_id>.yaml`` 读写。"""

    def __init__(
        self,
        plugin_id: str,
        version: str,
        *,
        global_default: Any = None,
        global_schema: Any = None,
        channel_default: Any = None,
        channel_schema: Any = None,
        store_dir: Path | None = None,
        plugin_dir: Path | None = None,
    ) -> None:
        self.plugin_id = plugin_id
        self.version = version
        self._store_dir = store_dir or _STORE_DIR.get() or Path("data/plugins")
        self._plugin_dir = plugin_dir or _PLUGIN_DIR.get()
        self._global_default = self._safe_load_dict(global_default)
        self._channel_default = self._safe_load_dict(channel_default)
        self._global_schema = global_schema
        self._channel_schema = channel_schema
        self._data: dict[str, Any] = self._load_or_init()

    def _safe_load_dict(self, raw: Any) -> dict[str, Any] | None:
        if raw is None:
            return None
        try:
            loaded = _load_structured(raw, self._plugin_dir)
        except Exception as exc:
            _log.warning(f"plugin default config load failed id={self.plugin_id} err={type(exc).__name__}: {exc}")
            return {}
        return loaded if isinstance(loaded, dict) else {}

    def _schema_dict(self, raw: Any) -> dict[str, Any] | None:
        if raw is None:
            return None
        try:
            loaded = _load_structured(raw, self._plugin_dir)
        except Exception:
            return None
        return loaded if isinstance(loaded, dict) else None

    @property
    def path(self) -> Path:
        return self._store_dir / "config" / f"{self.plugin_id}.yaml"

    def _default_doc(self) -> dict[str, Any]:
        return {
            "_version": self.version,
            "global": copy.deepcopy(self._global_default or {}),
            "channels": {},
        }

    def _write_doc(self, doc: dict[str, Any]) -> None:
        text = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)
        atomic_write_bytes(text.encode("utf-8"), self.path)

    def _load_or_init(self) -> dict[str, Any]:
        if not self.path.is_file():
            doc = self._default_doc()
            if self._global_default is not None or self._channel_default is not None:
                self._write_doc(doc)
            return doc

        try:
            loaded = yaml.safe_load(self.path.read_text(encoding="utf-8"))
        except Exception as exc:
            _log.warning(f"plugin config corrupted, resetting to default id={self.plugin_id} err={exc}")
            doc = self._default_doc()
            self._write_doc(doc)
            return doc

        if not isinstance(loaded, dict):
            doc = self._default_doc()
            self._write_doc(doc)
            return doc

        changed = False
        stored_ver = str(loaded.get("_version") or "0")
        global_block = loaded.get("global")
        if not isinstance(global_block, dict):
            global_block = copy.deepcopy(self._global_default or {})
            changed = True
        elif self._global_default is not None and compare_versions(stored_ver, self.version) < 0:
            merge_dict(global_block, self._global_default)
            changed = True

        g_schema = self._schema_dict(self._global_schema)
        if self._global_default is not None and not _validate_schema(global_block, g_schema):
            global_block = copy.deepcopy(self._global_default)
            changed = True

        channels = loaded.get("channels")
        if not isinstance(channels, dict):
            channels = {}
            changed = True
        elif self._channel_default is not None and compare_versions(stored_ver, self.version) < 0:
            for ch_id, ch_val in list(channels.items()):
                if isinstance(ch_val, dict):
                    merge_dict(ch_val, self._channel_default)
                else:
                    channels[ch_id] = copy.deepcopy(self._channel_default)
            changed = True

        doc = {"_version": self.version, "global": global_block, "channels": channels}
        if changed:
            self._write_doc(doc)
        return doc

    def get_config(self, key: str | None = None, channel_id: str | None = None) -> Any:
        if channel_id and self._channel_default is not None:
            channels = self._data.setdefault("channels", {})
            block = channels.get(str(channel_id))
            if not isinstance(block, dict):
                block = copy.deepcopy(self._channel_default)
            else:
                c_schema = self._schema_dict(self._channel_schema)
                if not _validate_schema(block, c_schema):
                    block = copy.deepcopy(self._channel_default)
        else:
            block = self._data.get("global")
            if not isinstance(block, dict):
                block = copy.deepcopy(self._global_default or {})

        if key is None:
            return copy.deepcopy(block)
        if key in block:
            return copy.deepcopy(block[key])
        default_src = (
            self._channel_default
            if (channel_id and self._channel_default is not None)
            else self._global_default
        )
        if isinstance(default_src, dict) and key in default_src:
            return copy.deepcopy(default_src[key])
        return None

    def set_config(self, key: str, value: Any, channel_id: str | None = None) -> None:
        if channel_id and self._channel_default is not None:
            channels = self._data.setdefault("channels", {})
            block = channels.setdefault(str(channel_id), copy.deepcopy(self._channel_default))
            block[key] = copy.deepcopy(value)
        else:
            block = self._data.setdefault("global", copy.deepcopy(self._global_default or {}))
            block[key] = copy.deepcopy(value)
        self._write_doc(self._data)

    def reload_from_disk(self) -> None:
        """控制台在线改写配置文件后刷新内存缓存。"""
        self._data = self._load_or_init()


__all__ = ["PluginConfigStore", "merge_dict", "plugin_store_scope"]
