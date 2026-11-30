"""表情标记与发送通道的离线测试。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from stellar.config import BotConfig
from stellar.conversation.reply import (
    ListReplyChannel,
    extract_choices,
    extract_images,
    extract_sticker,
    extract_voice_flag,
)
from stellar.conversation.trigger import TRIGGER_AMBIENT, build_context
from stellar.core.contracts import FaceEmoji, RequestContext
from stellar.core.errors import StellarError


@pytest.mark.parametrize(
    ("raw", "answer", "token"),
    [
        ("没事", "没事", ""),
        ("[[表情: s_123456789abc]]", "", "s_123456789abc"),
        ("辛苦了\r\n[表情： 安慰 ]。", "辛苦了", "安慰"),
        ("收到 ［［Sticker： 点头 ］］！", "收到", "点头"),
        ("上\n[[表情: 无语]]\n下\n[表情: 开心]!", "上\n下", "开心"),
        ("[[表情: 无语]]\n[[表情: ]]", "", ""),
        ("好了[[表情: 无语。]]", "好了", "无语"),
    ],
)
def test_extract_sticker(raw: str, answer: str, token: str) -> None:
    assert extract_sticker(raw) == (answer, token)


def test_extract_media_and_choices_from_tail_in_reverse_order() -> None:
    raw = "给你看看\n![参考](https://example.com/a.png)\n[[选项: 好 | 不好]]\n[[语音]]\n[[表情: 附和]]"
    body, images = extract_images(raw)
    body, sticker = extract_sticker(body)
    body, voice = extract_voice_flag(body)
    body, buttons = extract_choices(body)

    assert body == "给你看看"
    assert images == ["https://example.com/a.png"]
    assert sticker == "附和"
    assert voice
    assert [button.data for button in buttons] == ["好", "不好"]


async def test_list_reply_channel_records_sticker_path_and_clears_it() -> None:
    channel = ListReplyChannel()
    ctx = RequestContext("你好", "member")
    await channel.send(ctx, "你好")
    await channel.send(ctx, "", sticker="sticker.send.png")

    assert channel.sent == ["你好", ""]
    assert channel.stickers == ["sticker.send.png"]
    assert channel.sent_images == []
    channel.clear()
    assert channel.stickers == []


@pytest.mark.parametrize("interaction", [False, True])
async def test_qq_sticker_uses_a_separate_local_image_chain(work_dir: Path, interaction: bool) -> None:
    pytest.importorskip("amiyabot")
    from stellar.integrations.qq.channel import AmiyaBotReplyChannel, InteractionReplyResponder

    path = work_dir / "sticker.send.png"
    path.write_bytes(b"image bytes")
    callback = SimpleNamespace(response=SimpleNamespace(json={"id": "REPLY"}))
    send = AsyncMock(return_value=[callback] if interaction else callback)
    raw = InteractionReplyResponder(SimpleNamespace(reply=send), "appid") if interaction else SimpleNamespace(send=send)
    ctx = RequestContext("你好", "member", raw=raw)
    channel = AmiyaBotReplyChannel()

    await channel.send(ctx, "文字", sticker=str(path))
    assert send.await_count == 2
    text_chain, image_chain = (call.args[0] for call in send.await_args_list)
    assert [item.content for item in text_chain.chain] == ["文字"]
    assert [item.content for item in image_chain.chain] == [b"image bytes"]

    send.reset_mock()
    await channel.send(ctx, "", sticker=str(path))
    send.assert_awaited_once()
    send.return_value = [SimpleNamespace(response=SimpleNamespace(json={"code": 500}))]
    with pytest.raises(StellarError, match="sticker not sent"):
        await channel.send(ctx, "", sticker=str(path))


def test_trigger_context_carries_face_marker_and_images() -> None:
    url = "https://example.com/a.gif"
    message = SimpleNamespace(
        text='<faceType=6,faceId="",ext="eyJ0ZXh0IjoiW+aDiuiutl0ifQ==">',
        image=[url],
        message={},
    )

    ctx = build_context(message, BotConfig(), TRIGGER_AMBIENT)
    assert ctx is not None
    assert ctx.image_urls == [url]
    assert ctx.faces == [FaceEmoji("惊讶", 6, "")]
