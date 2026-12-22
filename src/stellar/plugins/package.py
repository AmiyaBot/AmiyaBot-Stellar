"""插件包校验、安全解压与 AST 静态预检（零代码执行）。"""

from __future__ import annotations

import ast
import io
import ntpath
import os
import re
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

MAX_ZIP_BYTES = 32 * 1024 * 1024
MAX_EXTRACTED_BYTES = 128 * 1024 * 1024
MAX_ZIP_ENTRIES = 1000
MAX_SINGLE_FILE_BYTES = 32 * 1024 * 1024
PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}\Z")
FORBIDDEN_SUFFIXES = (".pyc", ".pyo", ".so", ".pyd", ".dll", ".exe")
_COPY_CHUNK = 64 * 1024


class PackageError(ValueError):
    """插件包结构、路径、体积或元数据非法。"""


@dataclass(frozen=True)
class PackagePrecheck:
    """静态预检提取到的插件包信息。"""

    plugin_id: str
    version: str
    name: str
    root_dir: Path
    has_logo: bool


def _str_literal(node: ast.AST | None) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.strip()
    return ""


def _scan_bot_call(tree: ast.Module) -> tuple[str, str, str]:
    """从模块 AST 的 ``bot = <Call>(...)`` 提取 ``(plugin_id, version, name)`` 字面量。"""
    for stmt in tree.body:
        call: ast.Call | None = None
        if isinstance(stmt, ast.Assign):
            has_bot = any(isinstance(t, ast.Name) and t.id == "bot" for t in stmt.targets)
            if has_bot and isinstance(stmt.value, ast.Call):
                call = stmt.value
        elif isinstance(stmt, ast.AnnAssign):
            if isinstance(stmt.target, ast.Name) and stmt.target.id == "bot" and isinstance(stmt.value, ast.Call):
                call = stmt.value
        if call is None:
            continue

        kw = {item.arg: _str_literal(item.value) for item in call.keywords if item.arg}
        pos = [_str_literal(arg) for arg in call.args]
        name = kw.get("name") or (pos[0] if len(pos) > 0 else "")
        version = kw.get("version") or (pos[1] if len(pos) > 1 else "")
        plugin_id = kw.get("plugin_id") or (pos[2] if len(pos) > 2 else "")
        return plugin_id, version, name
    return "", "", ""


def _follow_bot_import(tree: ast.Module, base_dir: Path) -> Path | None:
    """跟进 ``from .<mod> import bot`` 定位实际定义 ``bot`` 的模块文件。"""
    for stmt in tree.body:
        if not isinstance(stmt, ast.ImportFrom) or stmt.level != 1:
            continue
        if not any(alias.name == "bot" or alias.asname == "bot" for alias in stmt.names):
            continue
        if not stmt.module:
            continue
        rel = Path(*stmt.module.split("."))
        py_file = base_dir / f"{rel}.py"
        if py_file.is_file():
            return py_file
        pkg_init = base_dir / rel / "__init__.py"
        if pkg_init.is_file():
            return pkg_init
    return None


def precheck_plugin_dir(plugin_dir: Path) -> PackagePrecheck:
    """用 AST 静态扫描插件入口提取字面量元数据（不执行任何插件代码）。"""
    init_file = plugin_dir / "__init__.py"
    if not init_file.is_file():
        raise PackageError("不是合法插件包：缺少 __init__.py")

    plugin_id = version = name = ""
    current: Path | None = init_file
    visited: set[Path] = set()
    for _ in range(3):
        if current is None or current in visited or not current.is_file():
            break
        visited.add(current)
        try:
            tree = ast.parse(current.read_text(encoding="utf-8"), filename=str(current))
        except (OSError, UnicodeDecodeError, SyntaxError) as exc:
            raise PackageError(f"插件入口解析失败：{exc}") from exc
        plugin_id, version, name = _scan_bot_call(tree)
        if plugin_id or version or name:
            break
        current = _follow_bot_import(tree, current.parent)

    if plugin_id and not PLUGIN_ID_RE.fullmatch(plugin_id):
        raise PackageError(f"非法的 plugin_id：{plugin_id!r}")

    return PackagePrecheck(
        plugin_id=plugin_id,
        version=version,
        name=name,
        root_dir=plugin_dir,
        has_logo=(plugin_dir / "logo.png").is_file(),
    )


def _split_raw_path(raw: str) -> tuple[list[str], bool]:
    """校验并拆分 zip 条目路径，返回 ``(路径段, 是否目录)``。"""
    if not raw or "\\" in raw or raw.startswith("/"):
        raise PackageError(f"非法的压缩包路径：{raw!r}")
    drive, _ = ntpath.splitdrive(raw)
    if drive or ":" in raw.split("/", 1)[0]:
        raise PackageError(f"压缩包路径不允许包含盘符：{raw!r}")
    is_dir = raw.endswith("/")
    cleaned = raw.rstrip("/")
    parts = cleaned.split("/") if cleaned else []
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise PackageError(f"压缩包路径包含非法片段：{raw!r}")
    return parts, is_dir


def _detect_strip_prefix(entries: list[tuple[zipfile.ZipInfo, list[str], bool]]) -> str | None:
    """根目录无 ``__init__.py`` 时，允许剥掉一层共同顶层包裹目录。"""
    files = {tuple(parts) for _, parts, is_dir in entries if not is_dir}
    if ("__init__.py",) in files:
        return None
    if not entries:
        return None
    top_names = {parts[0] for _, parts, _ in entries}
    if len(top_names) != 1:
        return None
    top = next(iter(top_names))
    if top == "__pycache__" or top.startswith("."):
        return None
    if (top, "__init__.py") in files:
        return top
    return None


def _validate_normalized_file(parts: list[str], info: zipfile.ZipInfo) -> None:
    if any(part == "__pycache__" or part.startswith(".") for part in parts):
        raise PackageError(f"不允许包含隐藏或缓存文件：{'/'.join(parts)}")
    filename = parts[-1].lower()
    if filename.endswith(FORBIDDEN_SUFFIXES):
        raise PackageError(f"不允许包含编译或可执行文件：{'/'.join(parts)}")
    if info.file_size > MAX_SINGLE_FILE_BYTES:
        raise PackageError(f"单文件超过体积上限（{MAX_SINGLE_FILE_BYTES // (1024 * 1024)} MiB）")


def _extract_stream(zf: zipfile.ZipFile, info: zipfile.ZipInfo, dest: Path, total_written: int) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    file_written = 0
    with zf.open(info, "r") as src, dest.open("wb") as out:
        while chunk := src.read(_COPY_CHUNK):
            file_written += len(chunk)
            total_written += len(chunk)
            if file_written > MAX_SINGLE_FILE_BYTES:
                raise PackageError("单文件解压后超过体积上限")
            if total_written > MAX_EXTRACTED_BYTES:
                raise PackageError("压缩包解压总大小超过限制")
            out.write(chunk)
    return total_written


def validate_and_extract_zip(source: bytes | Path, dest_parent: Path) -> PackagePrecheck:
    """校验 zip 安全性后解压到 ``dest_parent`` 下的临时目录并做 AST 预检。"""
    if isinstance(source, Path):
        if not source.is_file():
            raise PackageError(f"插件包不存在：{source}")
        if source.stat().st_size > MAX_ZIP_BYTES:
            raise PackageError("插件包体积超过 32 MiB 上限")
        stream: io.BytesIO | Path = source
    else:
        if len(source) > MAX_ZIP_BYTES:
            raise PackageError("插件包体积超过 32 MiB 上限")
        stream = io.BytesIO(source)

    dest_parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = dest_parent / f".tmp-{uuid4().hex}"
    try:
        with zipfile.ZipFile(stream, "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                raise PackageError(f"压缩包条目数超过 {MAX_ZIP_ENTRIES} 上限")

            raw_entries: list[tuple[zipfile.ZipInfo, list[str], bool]] = []
            for info in infos:
                if info.flag_bits & 0x1:
                    raise PackageError("不支持加密的插件压缩包")
                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise PackageError(f"不允许包含符号链接：{info.filename}")
                parts, is_dir = _split_raw_path(info.filename)
                raw_entries.append((info, parts, is_dir))

            prefix = _detect_strip_prefix(raw_entries)
            normalized_files: list[tuple[zipfile.ZipInfo, list[str]]] = []
            seen_paths: set[str] = set()
            declared_total = 0

            for info, parts, is_dir in raw_entries:
                rel_parts = parts[1:] if prefix else parts
                if not rel_parts:
                    continue
                rel_posix = "/".join(rel_parts)
                if rel_posix in seen_paths:
                    raise PackageError(f"压缩包存在重复条目：{rel_posix}")
                seen_paths.add(rel_posix)
                if is_dir:
                    if any(part == "__pycache__" or part.startswith(".") for part in rel_parts):
                        raise PackageError(f"不允许包含隐藏或缓存目录：{rel_posix}")
                    continue
                _validate_normalized_file(rel_parts, info)
                declared_total += info.file_size
                if declared_total > MAX_EXTRACTED_BYTES:
                    raise PackageError("压缩包解压总大小超过 128 MiB 上限")
                normalized_files.append((info, rel_parts))

            if not any(rel == ["__init__.py"] for _, rel in normalized_files):
                raise PackageError("不是合法插件包：缺少 __init__.py")

            tmp_dir.mkdir(parents=True, exist_ok=True)
            total_written = 0
            for info, rel_parts in normalized_files:
                total_written = _extract_stream(zf, info, tmp_dir.joinpath(*rel_parts), total_written)

        return precheck_plugin_dir(tmp_dir)
    except zipfile.BadZipFile as exc:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise PackageError("不是合法的 zip 文件") from exc
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def atomic_replace_dir(src_tmp: Path, target_dir: Path) -> None:
    """把临时目录原子替换到 ``target_dir``（失败时尽量恢复旧目录）。"""
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    backup_dir: Path | None = None
    if target_dir.exists():
        backup_dir = target_dir.parent / f".bak-{target_dir.name}-{uuid4().hex[:8]}"
        os.replace(target_dir, backup_dir)
    try:
        os.replace(src_tmp, target_dir)
    except Exception:
        if backup_dir is not None and backup_dir.exists() and not target_dir.exists():
            os.replace(backup_dir, target_dir)
        raise
    if backup_dir is not None and backup_dir.exists():
        shutil.rmtree(backup_dir, ignore_errors=True)


def atomic_write_bytes(data: bytes, target_file: Path) -> None:
    """先写同目录临时文件再 ``os.replace`` 落盘。"""
    target_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = target_file.parent / f".tmp-{target_file.name}-{uuid4().hex[:8]}"
    try:
        tmp_file.write_bytes(data)
        os.replace(tmp_file, target_file)
    finally:
        if tmp_file.exists():
            tmp_file.unlink(missing_ok=True)


__all__ = [
    "FORBIDDEN_SUFFIXES",
    "MAX_EXTRACTED_BYTES",
    "MAX_SINGLE_FILE_BYTES",
    "MAX_ZIP_BYTES",
    "MAX_ZIP_ENTRIES",
    "PLUGIN_ID_RE",
    "PackageError",
    "PackagePrecheck",
    "atomic_replace_dir",
    "atomic_write_bytes",
    "precheck_plugin_dir",
    "validate_and_extract_zip",
]
