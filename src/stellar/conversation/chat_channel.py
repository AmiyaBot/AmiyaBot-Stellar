"""回复通道装饰器：把真正发出去的群消息抄一份进聊天记录。

为什么抄在通道层而不是 Pipeline 的分支里：一次回复可能走文本分片、图片、语音、
表情四条出口，以后还会加；只有「所有出口都经过这里」才不用赌「每个分支都记得
补一行」。记录在发送**成功之后**才写，发失败的那条不会在窗口里凭空出现。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from stellar.core.chatlog import ROLE_BOT, ChatLog
from stellar.core.contracts import Button, RequestContext
from stellar.core.logging import get_logger


class ChatLogChannel:
    """``ReplyChannel`` 装饰器：原样转发，附带写一条机器人发言。"""

    def __init__(
        self,
        inner: object,
        log: ChatLog | None,
        *,
        name_of: Callable[[str], str] | None = None,
    ) -> None:
        # 不改协议类型：``ReplyChannel`` 是 Protocol，通道实现由装配根注入
        self.inner = inner
        self.log = log
        self.name_of = name_of

    async def send(
        self,
        ctx: RequestContext,
        text: str,
        images: Sequence[str] = (),
        buttons: Sequence[Sequence[Button]] = (),
        at: bool = False,
        proactive: bool = False,
        voice: str = "",
        sticker: str = "",
    ) -> None:
        await self.inner.send(  # type: ignore[attr-defined]
            ctx,
            text,
            images,
            buttons=buttons,
            at=at,
            proactive=proactive,
            voice=voice,
            sticker=sticker,
        )
        self._record(ctx, text, images, voice=bool(voice), sticker=bool(sticker))

    def _record(
        self,
        ctx: RequestContext,
        text: str,
        images: Sequence[str],
        *,
        voice: bool,
        sticker: bool,
    ) -> None:
        if self.log is None or ctx.channel != "group" or not ctx.channel_id:
            return
        name = ""
        if self.name_of is not None:
            try:
                name = self.name_of(ctx.channel_id)
            except Exception as exc:  # 群名/昵称解析失败只影响显示名
                get_logger(ctx.session_key, stage="chatlog").debug(
                    f"bot name resolve failed err={type(exc).__name__}: {exc}"
                )
        self.log.append(
            ctx.channel_id,
            ROLE_BOT,
            text=text,
            name=name,
            images=list(images),
            voice=voice,
            sticker=sticker,
            record=ctx.reply_record_id,
        )


__all__ = ["ChatLogChannel"]
