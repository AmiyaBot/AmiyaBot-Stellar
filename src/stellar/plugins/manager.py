"""插件管理器：发现、校验、加载生命周期、热替换与跨线程桥接。"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import yaml

from stellar.config.models import PluginsConfig
from stellar.core.contracts import PluginInfo
from stellar.core.logging import get_logger
from stellar.plugins.legacy.config import plugin_store_scope
from stellar.plugins.legacy.hooks import TimedTaskScheduler
from stellar.plugins.legacy.loader import LegacyPluginLoader
from stellar.plugins.package import (
    PLUGIN_ID_RE,
    PackageError,
    atomic_replace_dir,
    atomic_write_bytes,
    validate_and_extract_zip,
)
from stellar.plugins.registry import PluginRecord, PluginRegistry

_log = get_logger(stage="plugin")
_SLUG_SANITIZE_RE = re.compile(r"[^a-zA-Z0-9_]")


@dataclass
class UploadResult:
    """上传插件包的响应结构。"""

    ok: bool
    conflict: bool = False
    plugin_id: str = ""
    plugin: PluginInfo | None = None
    message: str = ""


def _read_doc_field(raw: Any, plugin_dir: Path) -> str:
    value = str(raw or "").strip()
    if not value:
        return ""
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = plugin_dir / candidate
    try:
        resolved = candidate.resolve()
        root = plugin_dir.resolve()
        if resolved == root or root in resolved.parents:
            if resolved.is_file():
                return resolved.read_text(encoding="utf-8")
    except OSError:
        return value
    return value


def _extract_info(bot: Any, *, source: str, path: str, plugin_dir: Path) -> PluginInfo:
    plugin_id = str(getattr(bot, "plugin_id", "") or "").strip()
    if not plugin_id or not PLUGIN_ID_RE.fullmatch(plugin_id):
        raise PackageError(f"非法的 plugin_id：{plugin_id!r}")
    name = str(getattr(bot, "name", "") or "").strip()
    version = str(getattr(bot, "version", "") or "").strip()
    if not name or not version:
        raise PackageError("插件缺少必填属性 name 或 version")
    priority_raw = getattr(bot, "priority", 1)
    try:
        priority = int(1 if priority_raw is None else priority_raw)
    except (TypeError, ValueError):
        priority = 1
    handlers = getattr(bot, "handlers", None) or getattr(bot, "_handlers", None) or ()
    return PluginInfo(
        plugin_id=plugin_id,
        name=name,
        version=version,
        priority=priority,
        plugin_type=str(getattr(bot, "plugin_type", "") or ""),
        description=str(getattr(bot, "description", "") or ""),
        document=_read_doc_field(getattr(bot, "document", ""), plugin_dir),
        instruction=_read_doc_field(getattr(bot, "instruction", ""), plugin_dir),
        source=source,
        path=path,
        state="loaded",
        handler_count=len(handlers) if hasattr(handlers, "__len__") else 0,
        has_logo=(plugin_dir / "logo.png").is_file(),
        has_config=(
            getattr(bot, "global_config_default", None) is not None
            or getattr(bot, "channel_config_default", None) is not None
        ),
        legacy=True,
    )


def _slug_for(label: str) -> str:
    cleaned = _SLUG_SANITIZE_RE.sub("_", label or "plugin").strip("_") or "plugin"
    return f"{cleaned}_{uuid4().hex[:8]}"


class PluginManager:
    """管理插件的扫描发现、加载生命周期、热替换与禁用状态。"""

    def __init__(self, cfg: PluginsConfig | None = None) -> None:
        self._cfg = cfg or PluginsConfig()
        self._op_lock = asyncio.Lock()
        self._read_lock = threading.RLock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loader = LegacyPluginLoader()
        self._registry = PluginRegistry()
        self._scheduler = TimedTaskScheduler()
        self._disabled: set[str] = self._load_disabled_state()

    @property
    def store_dir(self) -> Path:
        return Path(self._cfg.store_dir)

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def _state_file(self) -> Path:
        return self.store_dir / "state.json"

    def _load_disabled_state(self) -> set[str]:
        path = self._state_file()
        if not path.is_file():
            return set()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return set()
        items = data.get("disabled") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return set()
        return {str(item).strip() for item in items if str(item).strip()}

    def _save_disabled_state(self) -> None:
        payload = json.dumps({"disabled": sorted(self._disabled)}, ensure_ascii=False, indent=2)
        atomic_write_bytes(payload.encode("utf-8"), self._state_file())

    def snapshot(self) -> list[PluginInfo]:
        with self._read_lock:
            return self._registry.sorted_infos()

    def loaded_records(self) -> list[PluginRecord]:
        with self._read_lock:
            return self._registry.loaded_records()

    def get(self, plugin_id: str) -> PluginRecord | None:
        with self._read_lock:
            return self._registry.get(plugin_id)

    def logo_path(self, plugin_id: str) -> Path | None:
        if not PLUGIN_ID_RE.fullmatch(plugin_id or ""):
            return None
        with self._read_lock:
            rec = self._registry.get(plugin_id)
            if rec is None or rec.dir_path is None:
                return None
            root = rec.dir_path.resolve()
            candidate = (root / "logo.png").resolve()
            if candidate.parent == root and candidate.is_file():
                return candidate
            return None

    @staticmethod
    def discover_source_dirs(base: Path) -> tuple[list[Path], list[Path]]:
        """自顶向下扫描源码插件目录与 zip 包，命中插件目录即剪枝跳过子目录。"""
        if not base.is_dir():
            return [], []
        scan_root = base / "src" if (base / "src").is_dir() and not (base / "__init__.py").is_file() else base
        plugin_dirs: list[Path] = []
        zip_files: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(scan_root, topdown=True):
            dirnames[:] = sorted(name for name in dirnames if name != "__pycache__" and not name.startswith("."))
            current = Path(dirpath)
            if (current / "__init__.py").is_file():
                plugin_dirs.append(current)
                dirnames.clear()
                continue
            for fname in sorted(filenames):
                if fname.lower().endswith(".zip"):
                    zip_files.append(current / fname)
        return plugin_dirs, zip_files

    def _import_dir(
        self,
        plugin_dir: Path,
        *,
        source: str,
        path_label: str,
        load_order: int,
        package_path: Path | None = None,
    ) -> PluginRecord:
        slug = _slug_for(plugin_dir.name)
        try:
            with plugin_store_scope(self.store_dir, plugin_dir):
                module = self._loader.load(plugin_dir, slug)
            bot = getattr(module, "bot", None)
            if bot is None:
                raise PackageError("入口模块未导出 bot 实例")
            info = _extract_info(bot, source=source, path=path_label, plugin_dir=plugin_dir)
            return PluginRecord(
                info=info,
                instance=bot,
                slug=slug,
                dir_path=plugin_dir,
                package_path=package_path,
                load_order=load_order,
                source=source,
            )
        except Exception as exc:
            self._loader.unload(slug)
            fallback_id = plugin_dir.name if PLUGIN_ID_RE.fullmatch(plugin_dir.name) else f"invalid-{load_order}"
            info = PluginInfo(
                plugin_id=fallback_id,
                name=plugin_dir.name,
                version="?",
                source=source,
                path=path_label,
                state="failed",
                error=f"{type(exc).__name__}: {exc}",
            )
            _log.warning(f"plugin load failed source={source} path={path_label} err={info.error}")
            return PluginRecord(
                info=info,
                slug="",
                dir_path=plugin_dir,
                package_path=package_path,
                load_order=load_order,
                source=source,
            )

    def _finalize_records(self, candidates: list[PluginRecord]) -> list[PluginRecord]:
        seen_ids: set[str] = set()
        valid: list[PluginRecord] = []
        failed_dups: list[PluginRecord] = []
        for rec in candidates:
            if rec.info.state == "failed":
                failed_dups.append(rec)
                continue
            if rec.info.plugin_id in seen_ids:
                self._loader.unload(rec.slug)
                rec.instance = None
                rec.slug = ""
                rec.info.state = "failed"
                rec.info.error = "duplicate plugin_id"
                failed_dups.append(rec)
                continue
            seen_ids.add(rec.info.plugin_id)
            if rec.info.plugin_id in self._disabled:
                self._loader.unload(rec.slug)
                rec.instance = None
                rec.slug = ""
                rec.info.state = "disabled"
            valid.append(rec)

        # 依 priority 降序检查依赖与执行 install() → load()
        ordered = sorted(valid, key=lambda r: (-r.info.priority, r.load_order))
        available_versions = {
            r.info.plugin_id: r.info.version for r in ordered if r.info.state == "loaded"
        }
        for rec in ordered:
            if rec.info.state != "loaded":
                continue
            reqs = getattr(rec.instance, "requirements", None)
            reason = PluginRegistry.check_requirements(reqs, available_versions)
            if reason:
                rec.info.state = "missing_dependency"
                rec.info.error = reason
                available_versions.pop(rec.info.plugin_id, None)
                self._loader.unload(rec.slug)
                rec.instance = None
                rec.slug = ""

        installed: list[PluginRecord] = []
        for rec in ordered:
            if rec.info.state != "loaded":
                continue
            try:
                fn = getattr(rec.instance, "install", None)
                if callable(fn):
                    fn()
                installed.append(rec)
            except Exception as exc:
                rec.info.state = "failed"
                rec.info.error = f"install failed: {type(exc).__name__}: {exc}"
                _log.warning(f"plugin install failed id={rec.info.plugin_id} err={rec.info.error}")
                self._loader.unload(rec.slug)
                rec.instance = None
                rec.slug = ""

        for rec in installed:
            if rec.info.state != "loaded":
                continue
            try:
                fn = getattr(rec.instance, "load", None)
                if callable(fn):
                    fn()
            except Exception as exc:
                rec.info.state = "failed"
                rec.info.error = f"load failed: {type(exc).__name__}: {exc}"
                _log.warning(f"plugin load hook failed id={rec.info.plugin_id} err={rec.info.error}")
                self._loader.unload(rec.slug)
                rec.instance = None
                rec.slug = ""

        return ordered + failed_dups

    async def load_all(self) -> list[PluginInfo]:
        """按配置来源顺序扫描并加载所有插件。"""
        async with self._op_lock:
            await self._unload_all_locked()
            if not self._cfg.enabled:
                with self._read_lock:
                    self._registry.replace([])
                return []

            candidates: list[PluginRecord] = []
            order = 0
            work_root = self.store_dir / "extracted"
            if work_root.is_dir():
                for stale in work_root.iterdir():
                    if stale.is_dir() and stale.name.startswith((".scan-", ".tmp-", ".bak-")):
                        shutil.rmtree(stale, ignore_errors=True)
            for raw_dir in self._cfg.dirs:
                base = Path(raw_dir)
                dirs, zips = self.discover_source_dirs(base)
                for pdir in dirs:
                    order += 1
                    candidates.append(
                        self._import_dir(pdir, source="legacy-source", path_label=str(pdir), load_order=order)
                    )
                for zpath in zips:
                    order += 1
                    candidates.append(self._import_zip_file(zpath, work_root, source="legacy-zip", load_order=order))

            pkg_dir = self.store_dir / "packages"
            if pkg_dir.is_dir():
                for zpath in sorted(pkg_dir.glob("*.zip")):
                    order += 1
                    candidates.append(self._import_zip_file(zpath, work_root, source="upload", load_order=order))

            finalized = self._finalize_records(candidates)
            with self._read_lock:
                self._registry.replace(finalized)
                for rec in self._registry.loaded_records():
                    tasks = getattr(rec.instance, "_timed_tasks", None) or []
                    self._scheduler.start_plugin(rec.info.plugin_id, list(tasks))
                return self._registry.sorted_infos()

    def _import_zip_file(self, zpath: Path, work_root: Path, *, source: str, load_order: int) -> PluginRecord:
        try:
            pre = validate_and_extract_zip(zpath, work_root)
        except PackageError as exc:
            info = PluginInfo(
                plugin_id=zpath.stem if PLUGIN_ID_RE.fullmatch(zpath.stem) else f"badzip-{load_order}",
                name=zpath.name,
                version="?",
                source=source,
                path=str(zpath),
                state="failed",
                error=str(exc),
            )
            _log.warning(f"plugin zip invalid path={zpath} err={exc}")
            return PluginRecord(info=info, package_path=zpath, load_order=load_order, source=source)

        target_name = pre.plugin_id or f"zip-{load_order}-{uuid4().hex[:6]}"
        target_dir = work_root / f".scan-{target_name}-{uuid4().hex[:6]}"
        atomic_replace_dir(pre.root_dir, target_dir)
        return self._import_dir(
            target_dir,
            source=source,
            path_label=str(zpath),
            load_order=load_order,
            package_path=zpath,
        )

    async def upload_zip(self, data: bytes, filename: str = "", *, replace: bool = False) -> UploadResult:
        """两阶段校验并热加载上传的插件 zip。"""
        if not self._cfg.enabled:
            return UploadResult(ok=False, message="插件功能未启用")
        work_root = self.store_dir / "extracted"
        try:
            pre = validate_and_extract_zip(data, work_root)
        except PackageError as exc:
            return UploadResult(ok=False, message=str(exc))

        if pre.plugin_id and not replace and self.get(pre.plugin_id) is not None:
            shutil.rmtree(pre.root_dir, ignore_errors=True)
            return UploadResult(
                ok=False,
                conflict=True,
                plugin_id=pre.plugin_id,
                message=f"插件 {pre.plugin_id} 已存在，请确认是否替换",
            )

        async with self._op_lock:
            tmp_slug = _slug_for(pre.plugin_id or filename or "upload")
            precheck_store = work_root / f".precheck-{uuid4().hex[:8]}"
            try:
                with plugin_store_scope(precheck_store, pre.root_dir):
                    module = self._loader.load(pre.root_dir, tmp_slug)
                bot = getattr(module, "bot", None)
                if bot is None:
                    raise PackageError("入口模块未导出 bot 实例")
                info = _extract_info(bot, source="upload", path="", plugin_dir=pre.root_dir)
            except Exception as exc:
                self._loader.unload(tmp_slug)
                shutil.rmtree(pre.root_dir, ignore_errors=True)
                return UploadResult(ok=False, message=f"插件加载失败：{type(exc).__name__}: {exc}")
            finally:
                shutil.rmtree(precheck_store, ignore_errors=True)

            old_rec = self._registry.get(info.plugin_id)
            if old_rec is not None and not replace:
                self._loader.unload(tmp_slug)
                shutil.rmtree(pre.root_dir, ignore_errors=True)
                return UploadResult(
                    ok=False,
                    conflict=True,
                    plugin_id=info.plugin_id,
                    message=f"插件 {info.plugin_id} 已存在，请确认是否替换",
                )

            loaded_versions = {
                r.info.plugin_id: r.info.version
                for r in self._registry.records
                if r.info.state == "loaded" and r.info.plugin_id != info.plugin_id
            }
            req_err = PluginRegistry.check_requirements(getattr(bot, "requirements", None), loaded_versions)
            self._loader.unload(tmp_slug)
            if req_err:
                shutil.rmtree(pre.root_dir, ignore_errors=True)
                return UploadResult(ok=False, plugin_id=info.plugin_id, message=req_err)

            pkg_path = self.store_dir / "packages" / f"{info.plugin_id}-{info.version}.zip"
            target_dir = work_root / info.plugin_id
            backup_dir: Path | None = None
            if target_dir.exists():
                backup_dir = work_root / f".bak-{info.plugin_id}-{uuid4().hex[:8]}"
                target_dir.replace(backup_dir)

            if old_rec is not None:
                self._scheduler.stop_plugin(info.plugin_id)
            final_slug = _slug_for(info.plugin_id)
            try:
                atomic_replace_dir(pre.root_dir, target_dir)
                with plugin_store_scope(self.store_dir, target_dir):
                    module = self._loader.load(target_dir, final_slug)
                bot = getattr(module, "bot", None)
                if bot is None:
                    raise PackageError("入口模块未导出 bot 实例")
                info = _extract_info(bot, source="upload", path=str(pkg_path), plugin_dir=target_dir)
                install_fn = getattr(bot, "install", None)
                if callable(install_fn):
                    install_fn()
                load_fn = getattr(bot, "load", None)
                if callable(load_fn):
                    load_fn()
            except Exception as exc:
                self._loader.unload(final_slug)
                shutil.rmtree(target_dir, ignore_errors=True)
                shutil.rmtree(pre.root_dir, ignore_errors=True)
                if backup_dir is not None and backup_dir.exists():
                    backup_dir.replace(target_dir)
                if old_rec is not None and old_rec.instance is not None:
                    old_tasks = getattr(old_rec.instance, "_timed_tasks", None) or []
                    self._scheduler.start_plugin(info.plugin_id, list(old_tasks))
                return UploadResult(
                    ok=False, plugin_id=info.plugin_id, message=f"加载失败：{type(exc).__name__}: {exc}"
                )

            if backup_dir is not None and backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)
            if (
                old_rec is not None
                and old_rec.package_path is not None
                and old_rec.package_path != pkg_path
                and old_rec.package_path.parent == (self.store_dir / "packages")
                and old_rec.package_path.is_file()
            ):
                archive_dir = self.store_dir / "archive"
                archive_dir.mkdir(parents=True, exist_ok=True)
                old_rec.package_path.replace(archive_dir / old_rec.package_path.name)
            atomic_write_bytes(data, pkg_path)

            new_rec = PluginRecord(
                info=info,
                instance=bot,
                slug=final_slug,
                dir_path=target_dir,
                package_path=pkg_path,
                load_order=(old_rec.load_order if old_rec is not None else len(self._registry.records) + 1),
                source="upload",
            )
            updated = [r for r in self._registry.records if r.info.plugin_id != info.plugin_id]
            updated.append(new_rec)
            with self._read_lock:
                self._registry.replace(updated)

            if old_rec is not None and old_rec.instance is not None:
                self._uninstall_record(old_rec)
            new_tasks = getattr(bot, "_timed_tasks", None) or []
            self._scheduler.start_plugin(info.plugin_id, list(new_tasks))
            return UploadResult(ok=True, plugin_id=info.plugin_id, plugin=info, message="插件已加载")

    def _sync_call(self, coro: Any, *, timeout: float = 30.0) -> UploadResult:
        if self._loop is None:
            if hasattr(coro, "close"):
                coro.close()
            return UploadResult(ok=False, message="插件管理器未绑定运行事件循环")
        try:
            return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=timeout)
        except Exception as exc:
            _log.warning(f"sync plugin op failed err={type(exc).__name__}: {exc}")
            return UploadResult(ok=False, message=f"插件操作失败：{type(exc).__name__}")

    def upload_zip_sync(
        self,
        data: bytes,
        filename: str = "",
        *,
        replace: bool = False,
        timeout: float = 30.0,
    ) -> UploadResult:
        """供控制台同步 HTTP 线程调用：桥接到主事件循环执行。"""
        return self._sync_call(self.upload_zip(data, filename, replace=replace), timeout=timeout)

    async def toggle(self, plugin_id: str, enabled: bool) -> UploadResult:
        """启用或禁用指定插件并持久化禁用状态。"""
        if not PLUGIN_ID_RE.fullmatch(plugin_id or ""):
            return UploadResult(ok=False, message="非法的 plugin_id")
        async with self._op_lock:
            rec = self._registry.get(plugin_id)
            if rec is None:
                return UploadResult(ok=False, plugin_id=plugin_id, message="未找到该插件")
            if not enabled:
                self._disabled.add(plugin_id)
                self._save_disabled_state()
                self._scheduler.stop_plugin(plugin_id)
                self._uninstall_record(rec)
                rec.info.state = "disabled"
                rec.info.error = ""
                return UploadResult(ok=True, plugin_id=plugin_id, plugin=rec.info, message="插件已禁用")

            self._disabled.discard(plugin_id)
            self._save_disabled_state()
            if rec.info.state == "loaded" and rec.instance is not None:
                return UploadResult(ok=True, plugin_id=plugin_id, plugin=rec.info, message="插件已启用")
            if rec.dir_path is None or not rec.dir_path.is_dir():
                return UploadResult(ok=False, plugin_id=plugin_id, message="插件目录不存在")

            reloaded = self._import_dir(
                rec.dir_path,
                source=rec.source or "upload",
                path_label=rec.info.path,
                load_order=rec.load_order,
                package_path=rec.package_path,
            )
            if reloaded.info.state == "loaded":
                loaded_versions = {
                    r.info.plugin_id: r.info.version
                    for r in self._registry.records
                    if r.info.state == "loaded" and r.info.plugin_id != plugin_id
                }
                req_err = PluginRegistry.check_requirements(
                    getattr(reloaded.instance, "requirements", None), loaded_versions
                )
                if req_err:
                    reloaded.info.state = "missing_dependency"
                    reloaded.info.error = req_err
                    self._loader.unload(reloaded.slug)
                    reloaded.instance = None
                    reloaded.slug = ""
                else:
                    try:
                        for hook_name in ("install", "load"):
                            fn = getattr(reloaded.instance, hook_name, None)
                            if callable(fn):
                                fn()
                        tasks = getattr(reloaded.instance, "_timed_tasks", None) or []
                        self._scheduler.start_plugin(plugin_id, list(tasks))
                    except Exception as exc:
                        reloaded.info.state = "failed"
                        reloaded.info.error = f"{type(exc).__name__}: {exc}"
                        self._loader.unload(reloaded.slug)
                        reloaded.instance = None
                        reloaded.slug = ""

            updated = [r for r in self._registry.records if r.info.plugin_id != plugin_id]
            updated.append(reloaded)
            with self._read_lock:
                self._registry.replace(updated)
            ok = reloaded.info.state == "loaded"
            return UploadResult(
                ok=ok,
                plugin_id=plugin_id,
                plugin=reloaded.info,
                message="插件已启用" if ok else (reloaded.info.error or "启用失败"),
            )

    def toggle_sync(self, plugin_id: str, enabled: bool, *, timeout: float = 30.0) -> UploadResult:
        return self._sync_call(self.toggle(plugin_id, enabled), timeout=timeout)

    async def uninstall_uploaded(self, plugin_id: str) -> UploadResult:
        """卸载并移除通过控制台上传的插件包（源码目录插件不允许从此删除）。"""
        if not PLUGIN_ID_RE.fullmatch(plugin_id or ""):
            return UploadResult(ok=False, message="非法的 plugin_id")
        async with self._op_lock:
            rec = self._registry.get(plugin_id)
            if rec is None:
                return UploadResult(ok=False, plugin_id=plugin_id, message="未找到该插件")
            if rec.source != "upload":
                return UploadResult(ok=False, plugin_id=plugin_id, message="仅支持卸载控制台上传的插件包")
            self._scheduler.stop_plugin(plugin_id)
            self._uninstall_record(rec)
            self._disabled.discard(plugin_id)
            self._save_disabled_state()

            extracted_root = (self.store_dir / "extracted").resolve()
            if rec.dir_path is not None:
                try:
                    resolved = rec.dir_path.resolve()
                    if extracted_root in resolved.parents:
                        shutil.rmtree(resolved, ignore_errors=True)
                except OSError:
                    pass
            pkg_root = (self.store_dir / "packages").resolve()
            if rec.package_path is not None:
                try:
                    resolved_pkg = rec.package_path.resolve()
                    if pkg_root in resolved_pkg.parents:
                        resolved_pkg.unlink(missing_ok=True)
                except OSError:
                    pass

            with self._read_lock:
                self._registry.replace([r for r in self._registry.records if r.info.plugin_id != plugin_id])
            return UploadResult(ok=True, plugin_id=plugin_id, message="插件已卸载")

    def uninstall_sync(self, plugin_id: str, *, timeout: float = 30.0) -> UploadResult:
        return self._sync_call(self.uninstall_uploaded(plugin_id), timeout=timeout)

    def read_config_yaml(self, plugin_id: str) -> tuple[bool, str, str]:
        """读取插件独立 YAML 配置文本（``data/plugins/config/<plugin_id>.yaml``）。"""
        if not PLUGIN_ID_RE.fullmatch(plugin_id or ""):
            return False, "", "非法的 plugin_id"
        if self.get(plugin_id) is None:
            return False, "", "未找到该插件"
        cfg_file = self.store_dir / "config" / f"{plugin_id}.yaml"
        if not cfg_file.is_file():
            return True, "", ""
        try:
            return True, cfg_file.read_text(encoding="utf-8"), ""
        except OSError as exc:
            return False, "", f"读取插件配置失败：{type(exc).__name__}"

    async def save_config_yaml(self, plugin_id: str, yaml_text: str) -> UploadResult:
        """校验并写盘插件独立 YAML 配置，然后刷新运行中实例内存（不写 ``config.yaml``）。"""
        if not PLUGIN_ID_RE.fullmatch(plugin_id or ""):
            return UploadResult(ok=False, message="非法的 plugin_id")
        try:
            parsed = yaml.safe_load(yaml_text)
        except yaml.YAMLError as exc:
            return UploadResult(ok=False, plugin_id=plugin_id, message=f"YAML 格式无效：{exc}")
        if parsed is not None and not isinstance(parsed, dict):
            return UploadResult(ok=False, plugin_id=plugin_id, message="插件配置根节点必须是映射（key: value）")

        async with self._op_lock:
            rec = self._registry.get(plugin_id)
            if rec is None:
                return UploadResult(ok=False, plugin_id=plugin_id, message="未找到该插件")
            cfg_file = self.store_dir / "config" / f"{plugin_id}.yaml"
            atomic_write_bytes((yaml_text or "").encode("utf-8"), cfg_file)
            store = getattr(rec.instance, "_config_store", None) if rec.instance is not None else None
            if store is not None and hasattr(store, "reload_from_disk"):
                store.reload_from_disk()
            return UploadResult(ok=True, plugin_id=plugin_id, plugin=rec.info, message="插件配置已保存")

    def save_config_sync(self, plugin_id: str, yaml_text: str, *, timeout: float = 30.0) -> UploadResult:
        return self._sync_call(self.save_config_yaml(plugin_id, yaml_text), timeout=timeout)

    def _uninstall_record(self, rec: PluginRecord) -> None:
        if rec.instance is not None:
            try:
                fn = getattr(rec.instance, "uninstall", None)
                if callable(fn):
                    fn()
            except Exception as exc:
                _log.warning(f"plugin uninstall failed id={rec.info.plugin_id} err={type(exc).__name__}: {exc}")
            rec.instance = None
        if rec.slug:
            self._loader.unload(rec.slug)
            rec.slug = ""

    async def _unload_all_locked(self) -> None:
        self._scheduler.stop_all()
        for rec in self._registry.records:
            self._uninstall_record(rec)

    async def aclose(self) -> None:
        async with self._op_lock:
            await self._unload_all_locked()
            with self._read_lock:
                self._registry.replace([])


__all__ = ["PluginManager", "UploadResult"]
