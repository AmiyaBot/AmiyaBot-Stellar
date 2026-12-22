"""旧插件隔离加载器：独立包命名空间 + 按模块 ``__builtins__.__import__`` 拦截。

绝不修改全局 ``sys.path``，也不篡改全局 ``sys.modules["amiyabot"]`` 或 ``sys.modules["core"]``：
- Stellar 自身胶水层在启动时绑定真实框架对象，不受影响；
- 控制台同步线程热上传与主循环并发安全；
- 插件 handler 运行期延迟 ``import`` 依然命中 shim 兼容层。
"""

from __future__ import annotations

import builtins
import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

PLUGIN_NS_PREFIX = "stellar_plugins"
SHIM_ROOT = "stellar.plugins.legacy.shims"
_SHIM_TOPLEVELS = frozenset({"amiyabot", "core"})

_REGISTRY_LOCK = threading.RLock()
_ACTIVE_PLUGINS: dict[str, tuple[Path, Callable[..., ModuleType]]] = {}


class _NamespaceLoader(importlib.abc.Loader):
    def create_module(self, spec: importlib.machinery.ModuleSpec) -> ModuleType | None:
        return None

    def exec_module(self, module: ModuleType) -> None:
        return None


class _PluginSourceLoader(importlib.machinery.SourceFileLoader):
    def __init__(self, fullname: str, path: str, importer: Callable[..., ModuleType]) -> None:
        super().__init__(fullname, path)
        self._importer = importer

    def exec_module(self, module: ModuleType) -> None:
        custom_builtins = dict(builtins.__dict__)
        custom_builtins["__import__"] = self._importer
        module.__dict__["__builtins__"] = custom_builtins
        super().exec_module(module)


class _PluginNamespaceFinder(importlib.abc.MetaPathFinder):
    """仅接管 ``stellar_plugins.*`` 前缀的模块查找。"""

    def find_spec(
        self,
        fullname: str,
        path: Any = None,
        target: Any = None,
    ) -> importlib.machinery.ModuleSpec | None:
        if fullname == PLUGIN_NS_PREFIX:
            return importlib.machinery.ModuleSpec(fullname, _NamespaceLoader(), is_package=True)
        prefix = f"{PLUGIN_NS_PREFIX}."
        if not fullname.startswith(prefix):
            return None

        rest = fullname[len(prefix) :]
        slug, _, sub = rest.partition(".")
        with _REGISTRY_LOCK:
            entry = _ACTIVE_PLUGINS.get(slug)
        if entry is None:
            return None
        plugin_dir, importer = entry

        if not sub:
            target_file = plugin_dir / "__init__.py"
            is_pkg = True
            search_locs = [str(plugin_dir)]
        else:
            rel = Path(*sub.split("."))
            pkg_init = plugin_dir / rel / "__init__.py"
            py_file = plugin_dir / f"{rel}.py"
            if pkg_init.is_file():
                target_file = pkg_init
                is_pkg = True
                search_locs = [str(plugin_dir / rel)]
            elif py_file.is_file():
                target_file = py_file
                is_pkg = False
                search_locs = None
            else:
                return None

        if not target_file.is_file():
            return None
        loader = _PluginSourceLoader(fullname, str(target_file), importer)
        spec = importlib.util.spec_from_file_location(
            fullname,
            str(target_file),
            loader=loader,
            submodule_search_locations=search_locs,
        )
        if spec is not None and is_pkg:
            spec.submodule_search_locations = search_locs
        return spec


_FINDER = _PluginNamespaceFinder()


def _ensure_finder() -> None:
    with _REGISTRY_LOCK:
        if _FINDER not in sys.meta_path:
            sys.meta_path.insert(0, _FINDER)


def _import_shim(name: str, fromlist: tuple[str, ...]) -> ModuleType:
    top = name.split(".", 1)[0]
    target_name = f"{SHIM_ROOT}.{name}"
    try:
        mod = importlib.import_module(target_name)
    except ModuleNotFoundError as exc:
        if exc.name and (exc.name == target_name or exc.name.startswith(SHIM_ROOT)):
            raise ModuleNotFoundError(f"缺少兼容模块 {name}", name=name) from exc
        raise

    if not fromlist:
        return sys.modules[f"{SHIM_ROOT}.{top}"]

    for item in fromlist:
        if item == "*" or hasattr(mod, item):
            continue
        sub_target = f"{target_name}.{item}"
        try:
            importlib.import_module(sub_target)
        except ModuleNotFoundError as exc:
            if exc.name and (exc.name == sub_target or exc.name.startswith(SHIM_ROOT)):
                raise ModuleNotFoundError(f"缺少兼容模块 {name}.{item}", name=f"{name}.{item}") from exc
            raise
    return mod


def _make_importer(slug: str, plugin_dir: Path) -> Callable[..., ModuleType]:
    def _plugin_import(
        name: str,
        globals: dict[str, Any] | None = None,
        locals: dict[str, Any] | None = None,
        fromlist: tuple[str, ...] | list[str] = (),
        level: int = 0,
    ) -> Any:
        from_tuple = tuple(fromlist or ())
        if level == 0 and name:
            top = name.split(".", 1)[0]
            if top in _SHIM_TOPLEVELS:
                return _import_shim(name, from_tuple)
            if (plugin_dir / f"{top}.py").is_file() or (plugin_dir / top / "__init__.py").is_file():
                local_name = f"{PLUGIN_NS_PREFIX}.{slug}.{name}"
                mod = importlib.import_module(local_name)
                if not from_tuple:
                    return sys.modules[f"{PLUGIN_NS_PREFIX}.{slug}.{top}"]
                for item in from_tuple:
                    if item != "*" and not hasattr(mod, item):
                        sub_mod = f"{local_name}.{item}"
                        try:
                            importlib.import_module(sub_mod)
                        except ModuleNotFoundError:
                            pass
                return mod
        return builtins.__import__(name, globals, locals, from_tuple, level)

    return _plugin_import


class LegacyPluginLoader:
    """按独立命名空间加载、隔离并卸载插件模块。"""

    def load(self, plugin_dir: Path, slug: str) -> ModuleType:
        _ensure_finder()
        resolved_dir = plugin_dir.resolve()
        importer = _make_importer(slug, resolved_dir)
        full_name = f"{PLUGIN_NS_PREFIX}.{slug}"
        self.unload(slug)
        with _REGISTRY_LOCK:
            _ACTIVE_PLUGINS[slug] = (resolved_dir, importer)
        try:
            return importlib.import_module(full_name)
        except Exception:
            self.unload(slug)
            raise

    def unload(self, slug: str) -> None:
        prefix = f"{PLUGIN_NS_PREFIX}.{slug}"
        dot_prefix = f"{prefix}."
        with _REGISTRY_LOCK:
            _ACTIVE_PLUGINS.pop(slug, None)
            for name in list(sys.modules):
                if name == prefix or name.startswith(dot_prefix):
                    sys.modules.pop(name, None)


__all__ = ["PLUGIN_NS_PREFIX", "SHIM_ROOT", "LegacyPluginLoader"]
