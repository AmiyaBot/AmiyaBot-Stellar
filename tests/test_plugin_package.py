"""插件包安全校验、单层包裹规范化与 AST 静态预检测试。"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from stellar.plugins.package import (
    MAX_ZIP_BYTES,
    MAX_ZIP_ENTRIES,
    PackageError,
    atomic_replace_dir,
    precheck_plugin_dir,
    validate_and_extract_zip,
)


def _build_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_valid_root_and_wrapped_zip_with_ast_precheck(tmp_path: Path) -> None:
    """支持根目录与单层包裹目录，并静态跟进 ``from .main import bot`` 提取元数据。"""
    files = {
        "__init__.py": b"from .main import bot\n",
        "main.py": (
            b"class CustomBot:\n"
            b"    def __init__(self, **kw): pass\n"
            b"bot = CustomBot(name='Talking', version='1.8', plugin_id='amiyabot-talking')\n"
        ),
        "logo.png": b"png",
    }
    pre1 = validate_and_extract_zip(_build_zip(files), tmp_path / "ext1")
    assert pre1.plugin_id == "amiyabot-talking"
    assert pre1.version == "1.8"
    assert pre1.name == "Talking"
    assert pre1.has_logo is True
    assert (pre1.root_dir / "__init__.py").is_file()

    wrapped = {f"amiyabot-talking-1.8/{k}": v for k, v in files.items()}
    pre2 = validate_and_extract_zip(_build_zip(wrapped), tmp_path / "ext2")
    assert pre2.plugin_id == "amiyabot-talking"
    assert (pre2.root_dir / "main.py").is_file()


def test_missing_init_and_invalid_zip_rejected(tmp_path: Path) -> None:
    with pytest.raises(PackageError, match="合法的 zip"):
        validate_and_extract_zip(b"not a zip file", tmp_path)

    with pytest.raises(PackageError, match="__init__.py"):
        validate_and_extract_zip(_build_zip({"main.py": b"x = 1"}), tmp_path)


@pytest.mark.parametrize(
    "bad_name",
    [
        "../evil.py",
        "sub/../../evil.py",
        "/etc/passwd",
        "C:\\windows\\evil.py",
        "__pycache__/main.cpython-313.pyc",
        "main.pyc",
        "native.so",
        ".hidden_secret",
        "sub/.env",
    ],
)
def test_unsafe_paths_and_forbidden_files_rejected(tmp_path: Path, bad_name: str) -> None:
    raw = _build_zip({"__init__.py": b"bot = object()", bad_name: b"x"})
    with pytest.raises(PackageError):
        validate_and_extract_zip(raw, tmp_path)
    assert not list(tmp_path.glob("*"))


def test_symlink_encrypted_and_duplicate_entries_rejected(tmp_path: Path) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("__init__.py", b"bot = object()")
        sym = zipfile.ZipInfo("link.txt")
        sym.create_system = 3
        sym.external_attr = (0o120777 << 16)
        zf.writestr(sym, b"/etc/passwd")
    with pytest.raises(PackageError, match="符号链接"):
        validate_and_extract_zip(buf.getvalue(), tmp_path)

    import warnings

    dup_buf = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(dup_buf, "w") as zf:
            zf.writestr("__init__.py", b"a = 1")
            zf.writestr("__init__.py", b"a = 2")
    with pytest.raises(PackageError, match="重复条目"):
        validate_and_extract_zip(dup_buf.getvalue(), tmp_path)

    enc_raw = bytearray(_build_zip({"__init__.py": b"a = 1"}))
    cd_offset = enc_raw.index(b"PK\x01\x02")
    enc_raw[cd_offset + 8] |= 0x01
    with pytest.raises(PackageError, match="加密"):
        validate_and_extract_zip(bytes(enc_raw), tmp_path)


def test_size_and_entry_limits_rejected(tmp_path: Path) -> None:
    with pytest.raises(PackageError, match="32 MiB"):
        validate_and_extract_zip(b"x" * (MAX_ZIP_BYTES + 1), tmp_path)

    many = {f"f_{i}.txt": b"1" for i in range(MAX_ZIP_ENTRIES)}
    many["__init__.py"] = b"x = 1"
    with pytest.raises(PackageError, match="条目数"):
        validate_and_extract_zip(_build_zip(many), tmp_path)


def test_invalid_static_plugin_id_rejected(tmp_path: Path) -> None:
    pkg = tmp_path / "bad_id"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("bot = C(plugin_id='../bad')", encoding="utf-8")
    with pytest.raises(PackageError, match="plugin_id"):
        precheck_plugin_dir(pkg)


def test_atomic_replace_dir_recovers_old_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "target"
    target.mkdir()
    (target / "keep.txt").write_text("old", encoding="utf-8")

    src = tmp_path / "src_tmp"
    src.mkdir()
    (src / "new.txt").write_text("new", encoding="utf-8")

    real_replace = __import__("os").replace
    calls = 0

    def flaky_replace(a, b):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("disk error")
        return real_replace(a, b)

    monkeypatch.setattr("stellar.plugins.package.os.replace", flaky_replace)
    with pytest.raises(OSError):
        atomic_replace_dir(src, target)

    assert (target / "keep.txt").read_text(encoding="utf-8") == "old"
