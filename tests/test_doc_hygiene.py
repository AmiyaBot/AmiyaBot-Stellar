"""注释与文档的机器守卫：工单编号和日期戳不许出现在注释、docstring 与文档里。

对应 ``AGENTS.md`` 的注释纪律。工单编号指向仓库之外的计划，日期戳是过程记录，
两者都让后来者无从查起。
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TICKET_ID = re.compile(r"\bP[01]-\d{2}\b")
DATE_STAMP = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b20\d{2}-\d{2}\b")


def _python_sources() -> list[Path]:
    return sorted([*(ROOT / "src").rglob("*.py"), *(ROOT / "tests").rglob("*.py")])


def _comments_and_docstrings(path: Path) -> list[tuple[int, str]]:
    """``(行号, 文本)``：整行或行尾注释，加上模块 / 类 / 函数的 docstring。"""
    source = path.read_text(encoding="utf-8")
    items: list[tuple[int, str]] = [
        (tok.start[0], tok.string)
        for tok in tokenize.generate_tokens(io.StringIO(source).readline)
        if tok.type == tokenize.COMMENT
    ]
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            doc = ast.get_docstring(node)
            if doc:
                items.append((node.body[0].lineno, doc))
    return items


def _hits(path: Path, pattern: re.Pattern[str]) -> list[str]:
    where = path.relative_to(ROOT)
    if path.suffix == ".md":
        lines = path.read_text(encoding="utf-8").splitlines()
        return [f"{where}:{no}" for no, line in enumerate(lines, 1) if pattern.search(line)]
    return [f"{where}:{no}" for no, text in _comments_and_docstrings(path) if pattern.search(text)]


def _markdown_sources() -> list[Path]:
    return sorted((ROOT / "docs").glob("*.md")) + [ROOT / "README.md", ROOT / "AGENTS.md"]


def test_no_ticket_ids() -> None:
    hits = [hit for path in [*_python_sources(), *_markdown_sources()] for hit in _hits(path, TICKET_ID)]

    assert not hits, "工单编号指向仓库外的计划，写清楚约束本身：\n" + "\n".join(hits)


def test_no_date_stamps_in_comments() -> None:
    """外部接口的核对日期属于事实元数据，只写在 ``docs/UPSTREAM.md``。"""
    hits = [hit for path in _python_sources() for hit in _hits(path, DATE_STAMP)]

    assert not hits, "注释里不写日期戳，过程记录属于 commit message：\n" + "\n".join(hits)


def test_testing_doc_lists_every_test_file() -> None:
    """「改动前先看」表是测试地图的唯一来源：用例文件与表必须一一对应。"""
    testing_doc = (ROOT / "docs" / "TESTING.md").read_text(encoding="utf-8")
    listed = set(re.findall(r"`(test_\w+\.py)`", testing_doc))
    on_disk = {path.name for path in (ROOT / "tests").glob("test_*.py")}

    assert not on_disk - listed, f"这些用例文件没登记进 docs/TESTING.md：{sorted(on_disk - listed)}"
    assert not listed - on_disk, f"docs/TESTING.md 引用了不存在的用例文件：{sorted(listed - on_disk)}"
