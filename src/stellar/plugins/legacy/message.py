"""旧插件 ``Message`` 门面与 ``Chain`` 构建器复刻（纯标准库，零框架依赖）。"""

from __future__ import annotations

import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from stellar.core.contracts import PLACEHOLDER_TEXTS, PluginReply, RequestContext


class PluginUnsupportedError(RuntimeError):
    """旧插件调用了明确不支持的交互或平台特性（如 ``Message.wait``）。"""


@dataclass
class VerifyResult:
    """挂载在 ``data.verify`` 上的校验结果与关键载荷。"""

    result: bool = False
    weight: int = 1
    keypoint: Any = None


@dataclass
class _BotStub:
    appid: str = ""


class Chain:
    """兼容旧版 ``Chain(data, at=...)`` 链式回复构造器。"""

    def __init__(
        self,
        data: Message | None = None,
        at: bool = True,
        reference: bool = False,
        chain_builder: Any = None,
    ) -> None:
        self.data = data
        self._at = bool(at)
        self._reference = bool(reference)
        self.chain_builder = chain_builder
        self._texts: list[str] = []
        self._images: list[str] = []

    def text(self, text: str, auto_convert: bool = False) -> Chain:
        if text is not None:
            value = str(text)
            if value:
                self._texts.append(value)
        return self

    def text_image(self, text: str, *args: Any, **kwargs: Any) -> Chain:
        return self.text(text)

    def _add_image_item(self, item: str | bytes) -> None:
        if isinstance(item, bytes):
            tmp_dir = Path(tempfile.gettempdir()) / "stellar_plugin_images"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            img_path = tmp_dir / f"{uuid4().hex}.png"
            img_path.write_bytes(item)
            self._images.append(str(img_path))
            return
        value = str(item or "").strip()
        if value:
            self._images.append(value)

    def image(
        self,
        target: str | bytes | list[str | bytes] | None = None,
        url: str | None = None,
        download: bool | None = None,
    ) -> Chain:
        if target is not None:
            if isinstance(target, (list, tuple)):
                for entry in target:
                    self._add_image_item(entry)
            else:
                self._add_image_item(target)
        if url:
            self._add_image_item(url)
        return self

    def at(self, user: str | None = None, enter: bool = False) -> Chain:
        self._at = True
        if enter:
            self._texts.append("\n")
        return self

    def html(
        self,
        path: str,
        data: dict[str, Any] | list[Any] | None = None,
        width: int = 1280,
        height: int = 720,
        is_template: bool = True,
        render_time: int = 200,
    ) -> Chain:
        """D 级降级：不支持无头浏览器截图，保留提示文本与来源地址。"""
        label = str(path or "").strip()
        if label:
            self._texts.append(f"[网页内容暂不支持渲染：{label}]")
        return self

    def to_plugin_reply(self) -> PluginReply | None:
        text = "".join(self._texts).strip()
        images = list(self._images)
        if not text and not images:
            return None
        return PluginReply(text=text, images=images, at=self._at)


def reply_from_result(result: Any) -> PluginReply | None:
    """把处理器返回值（``Chain`` / ``str`` / ``PluginReply``）转为 ``PluginReply``。"""
    if result is None:
        return None
    if isinstance(result, PluginReply):
        return result if (result.text.strip() or result.images) else None
    if isinstance(result, Chain):
        return result.to_plugin_reply()
    if isinstance(result, str):
        text = result.strip()
        return PluginReply(text=text) if text else None
    return None


@dataclass
class Message:
    """从 ``RequestContext`` 投影出的旧插件 ``Message`` 门面。"""

    text: str = ""
    text_original: str = ""
    user_id: str = ""
    nickname: str = ""
    channel_id: str = ""
    guild_id: str = ""
    message_id: str = ""
    is_direct: bool = False
    is_admin: bool = False
    is_at: bool = False
    is_self: bool = False
    image: list[str] = field(default_factory=list)
    image_list: list[str] = field(default_factory=list)
    verify: VerifyResult = field(default_factory=VerifyResult)
    instance: _BotStub = field(default_factory=_BotStub)
    bot: _BotStub = field(default_factory=_BotStub)
    _send_cb: Callable[[PluginReply], Awaitable[None]] | None = field(default=None, repr=False)

    @classmethod
    def from_context(
        cls,
        ctx: RequestContext,
        *,
        send_cb: Callable[[PluginReply], Awaitable[None]] | None = None,
    ) -> Message:
        raw_text = (ctx.raw_text or "").strip()
        clean_text = (ctx.text or "").strip()
        if raw_text in PLACEHOLDER_TEXTS:
            raw_text = ""
        if clean_text in PLACEHOLDER_TEXTS:
            clean_text = ""
        if not raw_text:
            raw_text = clean_text
        stub = _BotStub(appid=ctx.account_id)
        imgs = list(ctx.image_urls)
        return cls(
            text=clean_text,
            text_original=raw_text,
            user_id=ctx.user_id,
            nickname=ctx.nickname or ctx.user_id,
            channel_id=ctx.channel_id,
            guild_id=ctx.guild_id,
            message_id=ctx.message_id,
            is_direct=(ctx.channel == "direct"),
            is_admin=ctx.is_admin,
            is_at=(ctx.origin == "mention"),
            is_self=False,
            image=imgs,
            image_list=list(imgs),
            instance=stub,
            bot=stub,
            _send_cb=send_cb,
        )

    async def send(self, reply: Chain | str | PluginReply) -> None:
        converted = reply_from_result(reply)
        if converted is None or self._send_cb is None:
            return
        await self._send_cb(converted)

    async def wait(self, *args: Any, **kwargs: Any) -> Any:
        raise PluginUnsupportedError("旧插件多轮等待 Message.wait 暂不支持（会阻塞会话锁）")

    async def wait_channel(self, *args: Any, **kwargs: Any) -> Any:
        raise PluginUnsupportedError("旧插件多轮等待 Message.wait_channel 暂不支持（会阻塞会话锁）")


__all__ = [
    "Chain",
    "Message",
    "PluginUnsupportedError",
    "VerifyResult",
    "reply_from_result",
]
