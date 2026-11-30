"""图片抓取：把 QQ/CDN 上的图片 URL 变成模型可直接吃下的 data URL。

为什么不用原始 URL 直传给模型：
1. QQ 图片链接带时效签名，模型侧拉取时可能已过期；
2. 部分 CDN 对非浏览器 UA 有防盗链；
3. 先落成 base64 能把「网络问题」和「模型问题」在日志里分开。

约束（对齐 ``ImageConfig``）：
- 单张超过 ``max_bytes`` 直接跳过，不截断（截断的图模型读出来是错误的）；
- Content-Type 必须是 ``image/*``，避免把 HTML 错误页当图片喂给模型；
- 任何失败都只记 warning 并返回 ``None``，绝不向上抛——图片是锦上添花，不能拖垮整条回复。
"""

from __future__ import annotations

import asyncio
import base64
import re
import time

import httpx2

from stellar.config import ImageConfig, MediaConfig
from stellar.core.logging import get_logger

_log = get_logger(stage="image")

# 允许的图片类型（QQ 常见为 jpg/png/gif/webp）
_ALLOWED_PREFIX = "image/"


class HttpImageFetcher:
    """基于 httpx2 的图片抓取器（与 mcp / openai 共用同一套 HTTP 栈）（默认不走环境代理，与 MCP 保持一致）。"""

    def __init__(self, cfg: ImageConfig | None = None, *, user_agent: str = "AmiyaBot-Stellar/0.1") -> None:
        self._cfg = cfg or ImageConfig()
        self._client = httpx2.AsyncClient(
            timeout=self._cfg.timeout_s,
            follow_redirects=True,
            trust_env=self._cfg.use_env_proxy,
            headers={"User-Agent": user_agent},
        )

    async def fetch_bytes(self, url: str) -> tuple[bytes, str] | None:
        """下载图片并返回 ``(原始字节, mime)``；失败返回 ``None``。

        出向发图要用原始字节（QQ 二进制直传），所以把校验逻辑做成共用的一层，
        ``fetch`` 只是在它之上再包一层 data URL。
        """
        url = (url or "").strip()
        if not url:
            return None
        if not url.startswith(("http://", "https://")):
            _log.warning(f"跳过非法图片地址 url={url[:80]}")
            return None

        try:
            response = await self._client.get(url)
        except Exception as exc:  # 网络问题不应影响主流程
            _log.warning(f"图片下载失败 url={url[:80]} err={type(exc).__name__}: {exc}")
            return None

        if response.status_code != 200:
            _log.warning(f"图片下载失败 url={url[:80]} status={response.status_code}")
            return None

        mime = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
        if not mime.startswith(_ALLOWED_PREFIX):
            _log.warning(f"图片类型不支持 url={url[:80]} content_type={mime or '-'}")
            return None

        data = response.content
        if not data:
            _log.warning(f"图片内容为空 url={url[:80]}")
            return None
        if len(data) > self._cfg.max_bytes:
            _log.warning(f"图片过大已跳过 url={url[:80]} bytes={len(data)} limit={self._cfg.max_bytes}")
            return None

        return data, mime

    async def fetch(self, url: str) -> str | None:
        """下载单张图片并编码为 data URL；失败返回 ``None``。"""
        got = await self.fetch_bytes(url)
        if got is None:
            return None

        data, mime = got
        encoded = base64.b64encode(data).decode("ascii")
        _log.info(f"图片已就绪 url={(url or '')[:60]} mime={mime} bytes={len(data)}")
        return f"data:{mime};base64,{encoded}"

    async def fetch_many(self, urls: list[str]) -> list[str]:
        """按配置上限抓取多张图片，跳过失败项，保持原顺序。"""
        selected = [u for u in (urls or []) if u][: max(0, self._cfg.max_images)]
        if not selected:
            return []
        if len(urls) > len(selected):
            _log.info(f"图片数量超限，仅处理前 {len(selected)} 张 total={len(urls)}")

        results: list[str] = []
        for url in selected:
            data_url = await self.fetch(url)
            if data_url:
                results.append(data_url)
        return results

    async def aclose(self) -> None:
        """释放连接池（吞掉关闭期异常）。"""
        try:
            await self._client.aclose()
        except Exception as exc:
            _log.warning(f"关闭图片客户端时出错：{type(exc).__name__}: {exc}")


# 预取用的宽松匹配：只用来「暖缓存」，误判的代价仅仅是一次多余的 GET，
# 而正式剥离正文里的图片链接仍由 ``conversation/reply.extract_images`` 负责。
_IMAGE_URL_RE = re.compile(
    r"https?://[^\s<>\"'()\[\]{}，。；：、！？（）]+?\.(?:png|jpe?g|gif|webp|bmp)"
    r"(?:\?[^\s<>\"'()\[\]{}，。；：、！？（）]*)?",
    re.IGNORECASE,
)

# 单次工具结果里最多预热几张。比 reply.max_images（默认 1）放宽到 3：
# 模型最终挑哪一张事先不知道，多暖两张的代价小于「图迟到」的代价。
_PREFETCH_MAX_URLS = 3
# 同时最多渲染几张：卡片图渲染开销大，并发太高会打满上游
_PREFETCH_CONCURRENCY = 2
# 同一 URL 在这段时间内只预热一次。服务端会排队渲染，
# 重复预热只会把后面的真实下载挤到队尾。
_PREFETCH_DEDUPE_S = 120.0
# 去重表的软上限：超过就顺手清掉过期项，避免长跑进程无限增长
_PREFETCH_DEDUPE_MAX = 256


def find_image_urls(text: str, limit: int = _PREFETCH_MAX_URLS) -> list[str]:
    """按出现顺序取出图片链接（去重，最多 ``limit`` 条）。"""
    if limit <= 0 or not text:
        return []
    found: list[str] = []
    for match in _IMAGE_URL_RE.finditer(text):
        url = match.group(0)
        if url not in found:
            found.append(url)
            if len(found) >= limit:
                break
    return found


class HttpImagePrefetcher:
    """在工具结果回填时就发起图片请求，把「按需渲染」的耗时往 LLM 生成阶段挪。

    只做一件事：GET 一次然后丢弃响应体。MCP 的卡片图（``/cards/.../artifact.png``）
    冷缓存 12–16s，预热过之后常见 0.3–0.6s（服务端缓存是尽力而为，不保证一定命中）。

    约束：
    - ``prefetch_text`` 是同步方法，**只负责派发任务**，调用方（Agent 主循环）不等待；
    - 任何失败只记 debug，绝不影响回答；
    - 进程退出时 ``aclose`` 取消未完成任务并关闭连接池。
    """

    def __init__(self, cfg: MediaConfig | None = None) -> None:
        self._cfg = cfg or MediaConfig()
        self._enabled = bool(self._cfg.prefetch_images)
        self._client = httpx2.AsyncClient(
            timeout=max(5.0, float(self._cfg.download_timeout)),
            follow_redirects=True,
            trust_env=False,  # 与 MCP/media 一致：内网地址不能被本机代理劫持
            headers={"User-Agent": "AmiyaBot-Stellar/0.1"},
        )
        self._semaphore = asyncio.Semaphore(_PREFETCH_CONCURRENCY)
        self._tasks: set[asyncio.Task[None]] = set()
        # url → 最近一次预热时刻（去重：同一张图不重复触发服务端渲染）
        self._recent: dict[str, float] = {}

    @property
    def enabled(self) -> bool:
        return self._enabled

    def prefetch_text(self, text: str) -> None:
        """从文本里认出图片链接并后台预热；开关关闭、无链接或不在事件循环内时静默返回。"""
        if not self._enabled:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # 不在事件循环里（理论上不会发生）：放弃预热
            return
        urls = self._fresh_urls(find_image_urls(text))
        if not urls:
            return
        for url in urls:
            task = loop.create_task(self._warm(url))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    def _fresh_urls(self, urls: list[str]) -> list[str]:
        """过滤掉最近预热过的 URL，并顺手清理过期记录。"""
        now = time.monotonic()
        if len(self._recent) > _PREFETCH_DEDUPE_MAX:
            self._recent = {
                url: at for url, at in self._recent.items() if now - at < _PREFETCH_DEDUPE_S
            }
        fresh: list[str] = []
        for url in urls:
            last = self._recent.get(url)
            if last is not None and now - last < _PREFETCH_DEDUPE_S:
                continue
            self._recent[url] = now
            fresh.append(url)
        return fresh

    async def _warm(self, url: str) -> None:
        """拉一次图片让服务端把它渲出来，内容直接丢弃。"""
        started = time.monotonic()
        try:
            async with self._semaphore:
                response = await self._client.get(url)
                await response.aclose()
            _log.debug(
                f"prefetch done url={url[:80]} status={response.status_code} "
                f"ms={int((time.monotonic() - started) * 1000)}"
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # 预热失败不影响主流程
            _log.debug(
                f"prefetch failed url={url[:80]} err={type(exc).__name__}: {exc} "
                f"ms={int((time.monotonic() - started) * 1000)}"
            )

    async def aclose(self) -> None:
        """取消未完成的预热并关闭连接池（吞掉关闭期异常）。"""
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks.clear()
        try:
            await self._client.aclose()
        except Exception as exc:
            _log.warning(f"关闭图片预热客户端时出错：{type(exc).__name__}: {exc}")


__all__ = ["HttpImageFetcher", "HttpImagePrefetcher", "find_image_urls"]
