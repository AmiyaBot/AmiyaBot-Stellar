"""语音消息：平台转写优先，没有转写也要让模型知道「他发了语音」。

真实场景：群里有人懒得打字，按住说一句「银灰精二要什么」。这条消息一个字都没有，
按「没内容就丢」的规则会被整条忽略——用户明明说了话，机器人却像没听见。

音频 URL 与平台转写都由框架解包（amiyabot>=2.1.9 的 ``Message.voice`` /
``voice_text``），这里只验证下游怎么消费它们。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from stellar.config import AmbientConfig, BotConfig
from stellar.conversation.payload import extract_voice
from stellar.conversation.trigger import (
    TRIGGER_AMBIENT,
    TRIGGER_IGNORE,
    TRIGGER_MENTION,
    build_context,
    classify,
)
from stellar.core.contracts import VOICE_ONLY_TEXT

VOICE_URL = "https://multimedia.nt.qq.com.cn/voice.wav"


def _msg(text: str = "", voice: str = "", voice_text: str = "", **overrides: Any) -> Any:
    """构造一条鸭子类型的群消息（链路里全部用 getattr 读）。"""
    fields: dict[str, Any] = {
        "text": text,
        "is_at": False,
        "is_direct": False,
        "is_self": False,
        "guild_id": "",
        "image": None,
        "voice": voice,
        "voice_text": voice_text,
        "user_id": "u1",
        "nickname": "甲",
        "channel_id": "G1",
        "message_id": "M1",
        "at_target": [],
        "reference_message_id": "",
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


# ---------------------------------------------------------------------------
# extract_voice：读得出、读不出都要有确定结果
# ---------------------------------------------------------------------------


def test_extract_voice_reads_url_and_transcript() -> None:
    url, asr = extract_voice(_msg(voice=VOICE_URL, voice_text="你好"))

    assert url == VOICE_URL
    assert asr == "你好"


def test_extract_voice_returns_empty_without_voice() -> None:
    assert extract_voice(_msg(text="普通消息")) == ("", "")


def test_extract_voice_tolerates_missing_fields() -> None:
    """假对象或更早的框架没有这两个属性时不能抛错。"""
    assert extract_voice(SimpleNamespace(text="hi")) == ("", "")


def test_extract_voice_ignores_blank_transcript() -> None:
    """空白转写不能变成「有内容」：那会让一条空语音被当成正常问题送去查库。"""
    url, asr = extract_voice(_msg(voice=VOICE_URL, voice_text="   "))

    assert url == VOICE_URL
    assert asr == ""


# ---------------------------------------------------------------------------
# 触发判定：语音不能被「没内容就丢」误杀
# ---------------------------------------------------------------------------


def test_voice_message_reaches_agent_when_mentioned() -> None:
    """@ 了机器人 + 只发语音：必须进 Agent，不能当成空消息。"""
    data = _msg(voice=VOICE_URL, is_at=True)

    assert classify(data, BotConfig(), AmbientConfig(enabled=True)) == TRIGGER_MENTION


def test_voice_message_counts_as_ambient_content() -> None:
    """没 @ 但发了语音，也是可以旁听的内容。"""
    data = _msg(voice=VOICE_URL)

    assert classify(data, BotConfig(), AmbientConfig(enabled=True)) == TRIGGER_AMBIENT


def test_voice_message_stays_ignored_when_ambient_disabled() -> None:
    """没开旁听时行为不变：语音只在被点名时才算数。"""
    data = _msg(voice=VOICE_URL)

    assert classify(data, BotConfig(), AmbientConfig(enabled=False)) == TRIGGER_IGNORE


# ---------------------------------------------------------------------------
# build_context：转写当正文，没转写给出可读的替代
# ---------------------------------------------------------------------------


def test_build_context_uses_platform_transcript() -> None:
    data = _msg(voice=VOICE_URL, voice_text="银灰精二需要什么材料", is_at=True)

    ctx = build_context(data, BotConfig(), TRIGGER_MENTION)

    assert ctx is not None
    assert ctx.text == "（语音转写）银灰精二需要什么材料"
    assert ctx.has_voice


def test_build_context_marks_untranscribed_voice() -> None:
    """只有音频没有转写：不能丢，也不能假装知道内容。"""
    data = _msg(voice=VOICE_URL, is_at=True)

    ctx = build_context(data, BotConfig(), TRIGGER_MENTION)

    assert ctx is not None
    assert ctx.text == VOICE_ONLY_TEXT
    assert ctx.has_voice


def test_build_context_keeps_text_and_appends_transcript() -> None:
    """文字配语音：两句都是他说的，都留着。"""
    data = _msg(text="听这个", voice=VOICE_URL, voice_text="刚抽到银灰", is_at=True)

    ctx = build_context(data, BotConfig(), TRIGGER_MENTION)

    assert ctx is not None
    assert ctx.text == "听这个\n（语音转写）刚抽到银灰"


def test_build_context_flags_plain_text_without_voice() -> None:
    ctx = build_context(_msg(text="银灰精二", is_at=True), BotConfig(), TRIGGER_MENTION)

    assert ctx is not None
    assert ctx.has_voice is False
