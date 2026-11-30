"""出图预热测试：从工具结果里认出链接、后台派发、可整体关闭。

为什么要这层：MCP 的卡片图按需渲染，首次拉取慢。
工具结果一回来就 GET 一次，渲染就能和最后一次 LLM 生成重叠。
"""

from __future__ import annotations

import asyncio

from stellar.config import MediaConfig
from stellar.integrations.media import HttpImagePrefetcher, find_image_urls

PNG = "https://example.com/cards/a.png"
JPG = "https://example.com/b.jpg"


def test_find_image_urls_keeps_order_and_dedupes() -> None:
    """按出现顺序取链接，重复的只留一条。"""
    urls = find_image_urls(f"{PNG} 和 {JPG} 再来一次 {PNG}")

    assert urls == [PNG, JPG]


def test_find_image_urls_ignores_non_images_and_limits() -> None:
    """普通网页链接不预热；``limit`` 生效，0 表示不取。"""
    assert find_image_urls("资料在 https://prts.wiki/w/银灰 这里") == []

    many = " ".join(f"https://example.com/{i}.png" for i in range(5))
    assert len(find_image_urls(many, limit=2)) == 2
    assert find_image_urls(PNG, limit=0) == []
    assert find_image_urls("") == []


async def test_prefetch_dispatches_background_tasks(monkeypatch) -> None:  # pytest fixture
    """``prefetch_text`` 只派发任务、不阻塞调用方。"""
    prefetcher = HttpImagePrefetcher(MediaConfig(prefetch_images=True))
    seen: list[str] = []

    async def _fake_warm(url: str) -> None:
        seen.append(url)

    monkeypatch.setattr(prefetcher, "_warm", _fake_warm)

    prefetcher.prefetch_text(f"卡片给你\n{PNG}")
    await asyncio.gather(*prefetcher._tasks)  # 直接等已派发的任务，避免时序抖动

    assert seen == [PNG]
    await prefetcher.aclose()


async def test_prefetch_disabled_does_nothing(monkeypatch) -> None:  # pytest fixture
    """``media.prefetch_images=false`` 时一张都不预热。"""
    prefetcher = HttpImagePrefetcher(MediaConfig(prefetch_images=False))

    async def _fake_warm(url: str) -> None:  # pragma: no cover - 不应被调用
        raise AssertionError(f"关闭预热后不应派发任务：{url}")

    monkeypatch.setattr(prefetcher, "_warm", _fake_warm)

    prefetcher.prefetch_text(f"卡片 {PNG}")

    assert not prefetcher._tasks
    await prefetcher.aclose()


async def test_same_url_is_prefetched_only_once(monkeypatch) -> None:  # pytest fixture
    """同一张图在去重窗口内只预热一次（服务端会排队渲染，重复触发反而更慢）。"""
    prefetcher = HttpImagePrefetcher(MediaConfig(prefetch_images=True))
    seen: list[str] = []

    async def _fake_warm(url: str) -> None:
        seen.append(url)

    monkeypatch.setattr(prefetcher, "_warm", _fake_warm)

    prefetcher.prefetch_text(f"第一次 {PNG}")
    await asyncio.gather(*prefetcher._tasks)
    prefetcher.prefetch_text(f"第二次 {PNG}")
    await asyncio.gather(*prefetcher._tasks)

    assert seen == [PNG]
    await prefetcher.aclose()
