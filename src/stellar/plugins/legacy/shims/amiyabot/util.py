"""``amiyabot.util`` 兼容垫片。"""

import zipfile
from pathlib import Path

from stellar.plugins.legacy.shims.core.util import (
    AttrDict,
    attrdict,
    chinese_to_digits,
    create_dir,
    extract_time,
    find_most_similar,
    integer,
    merge_dict,
    read_yaml,
    remove_punctuation,
    remove_xml_tag,
    run_in_thread_pool,
    singleton,
    snake_case_to_pascal_case,
)


def extract_zip(file_path: str | Path, dest_dir: str | Path, overwrite: bool = False) -> str:
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(file_path, "r") as zf:
        zf.extractall(dest)
    return str(dest)


__all__ = [
    "AttrDict",
    "attrdict",
    "chinese_to_digits",
    "create_dir",
    "extract_time",
    "extract_zip",
    "find_most_similar",
    "integer",
    "merge_dict",
    "read_yaml",
    "remove_punctuation",
    "remove_xml_tag",
    "run_in_thread_pool",
    "singleton",
    "snake_case_to_pascal_case",
]
