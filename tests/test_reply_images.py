"""回复插图测试：把 MCP 返回的图片链接从正文里剥出来，交给通道发富媒体。

只测「认出哪些是图」这一层——上传与 ``msg_type=7`` 由 ``amiyabot`` 的
``Chain.image()`` 负责，本层不碰协议。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from stellar.config import ReplyConfig
from stellar.conversation.reply import ListReplyChannel, extract_images, strip_image_urls
from tests.conftest import FakeLLMClient, FakeToolSession, make_ctx, make_tool, text_response

PNG = "https://media.prts.wiki/logo.png"
JPG = "https://example.com/a/b.jpg"


def _session() -> FakeToolSession:
    """一个只有 search 的假会话：让 Agent 不进入 kb_unavailable 降级分支。"""
    return FakeToolSession("fake", [make_tool("fake", "search")], {})


def test_markdown_image_is_removed_and_returned() -> None:
    """``![alt](url)`` 整段从正文剔除，URL 进入图片列表。"""
    text, images = extract_images(f"银灰的立绘是这样的：\n![立绘]({PNG})\n博士你看。")

    assert images == [PNG]
    assert "![" not in text
    assert PNG not in text
    assert "银灰的立绘是这样的" in text and "博士你看" in text


def test_bare_image_url_is_removed() -> None:
    """裸链接同样识别（扩展名白名单），且保留其它正文。"""
    text, images = extract_images(f"给你找了两张图\n{PNG}\n{JPG}\n先看这两张")

    assert images == [PNG, JPG]
    assert PNG not in text and JPG not in text
    assert text.startswith("给你找了两张图")


def test_non_image_url_is_kept() -> None:
    """普通网页链接不能被误当成图片。"""
    text, images = extract_images("资料在 https://prts.wiki/w/银灰 这里")

    assert images == []
    assert "https://prts.wiki/w/银灰" in text


def test_limit_drops_overflow_urls() -> None:
    """超过上限的链接也从正文剔除：满屏裸 URL 比少发几张图更糟。"""
    urls = [f"https://example.com/{i}.png" for i in range(4)]
    text, images = extract_images(" ".join(urls), limit=2)

    assert images == urls[:2]
    assert "http" not in text, "超出上限的图片链接不能留在正文里当文本发出去"


def test_many_image_urls_leave_no_bare_links() -> None:
    """工具一次返回十几张图（皮肤列表）时，正文里不能剩裸链接。"""
    urls = [f"https://example.com/skins/{i}.webp" for i in range(12)]
    text, images = extract_images("阿米娅的皮肤有这些：\n" + "\n".join(urls), limit=3)

    assert len(images) == 3
    assert "http" not in text
    assert "阿米娅的皮肤有这些" in text


def test_duplicate_url_only_sent_once() -> None:
    """同一条链接出现多次只发一张，正文里也不留裸 URL。"""
    text, images = extract_images(f"![a]({PNG}) 再来一次 {PNG}")

    assert images == [PNG]
    assert PNG not in text


def test_url_only_line_does_not_leave_blank_line() -> None:
    """URL 独占一行时连行尾换行一起删：空行现在是消息分条，不能凭空多一个。"""
    text, images = extract_images(f"上\n{PNG}\n下")

    assert images == [PNG]
    assert text == "上\n下"


def test_default_reply_sends_at_most_one_image() -> None:
    """群聊里每张图都是一条独立消息：默认只发 1 张，多图就是刷屏。"""
    assert ReplyConfig().max_images == 1


def test_strip_image_urls_removes_every_link() -> None:
    """主动接话用：图片链接全部剥掉，一张也不返回。"""
    urls = [f"https://example.com/{i}.png" for i in range(3)]
    text = strip_image_urls("这模组是给海嗣加护盾的\n" + "\n".join(urls))

    assert "http" not in text
    assert text == "这模组是给海嗣加护盾的"


def test_limit_zero_disables_extraction() -> None:
    """``limit=0`` 表示关闭出图，正文原样返回。"""
    text, images = extract_images(f"看这个 {PNG}", limit=0)

    assert images == []
    assert text == f"看这个 {PNG}"


def test_tidy_collapses_blank_lines() -> None:
    """URL 被剔除后留下的空行要合并，不能发出大段空白。"""
    text, _ = extract_images(f"上\n\n{PNG}\n\n\n下")

    assert "\n\n\n" not in text
    assert text == "上\n\n下"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("没有图片", []),
        ("", []),
    ],
)
def test_no_image_cases(text: str, expected: list[str]) -> None:
    """没有图片时不应产生任何副作用。"""
    rest, images = extract_images(text)

    assert images == expected
    assert rest == text.strip()


async def test_pipeline_sends_images_after_text(
    make_agent: Callable[..., Any],
    make_pipeline: Callable[..., Any],
    channel: ListReplyChannel,
) -> None:
    """端到端：模型回复里带图 → 文字一条、图片单独一条，正文不含 URL。"""
    answer = f"博士，这是银灰的立绘。\n![立绘]({PNG})"
    pipeline = make_pipeline(
        make_agent(FakeLLMClient([text_response(answer)]), [_session()])
    )

    await pipeline.handle(make_ctx())

    assert channel.sent == ["博士，这是银灰的立绘。", ""]  # 第二条只带图，正文为空
    assert channel.images == [[], [PNG]]
    assert channel.sent_images == [PNG]


async def test_pipeline_sends_only_images_when_text_is_pure_url(
    make_agent: Callable[..., Any],
    make_pipeline: Callable[..., Any],
    channel: ListReplyChannel,
) -> None:
    """回复只有一个图片链接时，不发空文本消息，只发图。"""
    pipeline = make_pipeline(
        make_agent(FakeLLMClient([text_response(PNG)]), [_session()])
    )

    await pipeline.handle(make_ctx())

    assert channel.sent == [""]
    assert channel.sent_images == [PNG]


async def test_url_between_lines_does_not_create_extra_message(
    make_agent: Callable[..., Any],
    make_pipeline: Callable[..., Any],
    channel: ListReplyChannel,
) -> None:
    """夹在两句之间的 URL 被删掉后不能留下空行（否则会被当成一次分条）。"""
    answer = f"上面一句\n{PNG}\n下面一句"
    pipeline = make_pipeline(make_agent(FakeLLMClient([text_response(answer)]), [_session()]))

    await pipeline.handle(make_ctx())

    assert channel.sent == ["上面一句\n下面一句", ""]
    assert channel.images == [[], [PNG]]
