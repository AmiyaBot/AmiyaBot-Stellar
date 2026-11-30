"""语音回复：只在用户要听时合成，失败降级为只发文字。

TTS 是按字符计费的外部调用（每万字符 3 元，汉字算 2），所以三件事必须有测试：
标记解析（解析不到会把 ``[[语音]]`` 原样发进群）、截断（不为长回复付超额的钱）、
失败降级（语音挂了不能影响已经发出去的正文）。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import Any

import pytest

from stellar.agent.agent import AgentResult
from stellar.config import BotConfig, MemoryConfig, ReplyConfig, TTSConfig
from stellar.conversation.memory import SessionMemory
from stellar.conversation.pipeline import Pipeline, SessionGate
from stellar.conversation.reply import ListReplyChannel, extract_voice_flag
from stellar.integrations.tts import (
    AmiyaTTS,
    DeepSeekTTS,
    ModelVerseTTS,
    ModelVerseVoiceAdmin,
    ModelVerseVoiceError,
    billing_chars,
    clamp_text,
)
from tests.conftest import make_ctx


class FakeReply:
    """假的 HTTP 响应（只用到 status_code / content）。"""

    def __init__(self, status_code: int = 200, content: bytes = b"") -> None:
        self.status_code = status_code
        self.content = content


def _client(reply: Any = None, *, error: BaseException | None = None, **kwargs: Any) -> tuple[DeepSeekTTS, list]:
    """构造一个注入假投递器的客户端，返回 ``(client, 收到的请求列表)``。"""
    seen: list[dict[str, Any]] = []

    async def poster(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> Any:
        seen.append({"url": url, "headers": headers, "payload": payload, "timeout": timeout})
        if error is not None:
            raise error
        return reply

    return DeepSeekTTS("test-key", poster=poster, **kwargs), seen


# ---------------------------------------------------------------------------
# 计费与截断
# ---------------------------------------------------------------------------


def test_billing_chars_counts_cjk_as_two() -> None:
    """平台口径：汉字 2，字母数字 1。日志里的成本估算要跟账单对得上。"""
    assert billing_chars("银灰") == 4
    assert billing_chars("abc123") == 6
    assert billing_chars("银灰 abc") == 4 + 4


def test_clamp_text_truncates_to_limit() -> None:
    assert clamp_text("abcdef", 3) == "abc"


def test_clamp_text_keeps_short_text() -> None:
    assert clamp_text("  你好  ", 10) == "你好"


def test_clamp_text_zero_means_no_limit() -> None:
    """``max_chars=0`` 按「不限」处理——平台自己有 1 万计费字符的上限。"""
    assert clamp_text("abcdef", 0) == "abcdef"


# ---------------------------------------------------------------------------
# 合成账号：留空复用模型 key，填了就用自己的
# ---------------------------------------------------------------------------


def test_tts_blank_key_normalizes_to_none() -> None:
    """留空必须是 ``None``，装配层才能回落到 ``llm.api_key``。"""
    assert TTSConfig().api_key is None
    assert TTSConfig(api_key="  ").api_key is None


def test_tts_key_kept_when_filled() -> None:
    """填了就用它——主模型换 Gemini 后，合成的 key 必须能独立于 ``llm.api_key``。"""
    assert TTSConfig(api_key=" sk-deepseek ").api_key == "sk-deepseek"


# ---------------------------------------------------------------------------
# 合成：成功与各种失败
# ---------------------------------------------------------------------------


async def test_synthesize_returns_audio_bytes() -> None:
    client, seen = _client(FakeReply(200, b"RIFFxxxx"))

    audio = await client.synthesize("银灰精二需要什么材料")

    assert audio == b"RIFFxxxx"
    assert len(seen) == 1
    assert seen[0]["url"].endswith("/v1/tools/tts")
    assert seen[0]["payload"]["voice_id"] == "stella"
    assert seen[0]["payload"]["format"] == "wav"
    assert seen[0]["headers"]["Authorization"] == "Bearer test-key"


async def test_synthesize_truncates_before_sending() -> None:
    """超长文本必须先截：按字符计费，不截就是替一条回复多付几倍的钱。"""
    client, seen = _client(FakeReply(200, b"x"), max_chars=5)

    await client.synthesize("一二三四五六七八九十")

    assert seen[0]["payload"]["text"] == "一二三四五"


async def test_synthesize_returns_none_on_platform_rejection() -> None:
    """400 多是内容审核或空文本：同一段再请求一次只会再花一次钱。"""
    client, _ = _client(FakeReply(400, b'{"error": "Content Exists Risk"}'))

    assert await client.synthesize("某段被拒的文本") is None


async def test_synthesize_returns_none_on_empty_audio() -> None:
    client, _ = _client(FakeReply(200, b""))

    assert await client.synthesize("你好") is None


async def test_synthesize_returns_none_on_timeout() -> None:
    client, _ = _client(error=TimeoutError())

    assert await client.synthesize("你好") is None


async def test_synthesize_returns_none_on_network_error() -> None:
    client, _ = _client(error=OSError("connection reset"))

    assert await client.synthesize("你好") is None


async def test_synthesize_skips_empty_text() -> None:
    """空文本不发请求：省一次调用，也省一次 400。"""
    client, seen = _client(FakeReply(200, b"x"))

    assert await client.synthesize("   ") is None
    assert seen == []


# ---------------------------------------------------------------------------
# 标记解析
# ---------------------------------------------------------------------------


def test_extract_voice_flag_strips_marker() -> None:
    text, want = extract_voice_flag("银灰精二要四枚近卫双芯片\n[[语音]]")

    assert want is True
    assert text == "银灰精二要四枚近卫双芯片"


def test_extract_voice_flag_removes_marker_between_paragraphs() -> None:
    """标记夹在两段之间时，删完不能留下空行——空行会被当成分条符。"""
    text, want = extract_voice_flag("第一段\n[[语音]]\n第二段")

    assert want is True
    assert "\n\n" not in text


def test_extract_voice_flag_tolerates_loose_syntax() -> None:
    """模型偶尔少写一层括号或换英文：解析不到就会把标记原样发进群。"""
    for raw in ("[[语音]]", "[语音]", "[[Voice]]", "[[语音]]。"):
        _, want = extract_voice_flag(f"正文\n{raw}")
        assert want is True, f"没认出 {raw!r}"


def test_extract_voice_flag_keeps_plain_text() -> None:
    text, want = extract_voice_flag("银灰精二要四枚近卫双芯片")

    assert want is False
    assert text == "银灰精二要四枚近卫双芯片"


def test_extract_voice_flag_counts_once() -> None:
    """写两次也只念一遍：一条回复只合成一次。"""
    text, want = extract_voice_flag("正文\n[[语音]]\n[[语音]]")

    assert want is True
    assert "语音" not in text


# ---------------------------------------------------------------------------
# 端到端：模型写了标记，通道才会收到语音
# ---------------------------------------------------------------------------


class _StubAgent:
    """固定回一段文本的 Agent（不连 LLM），并记录每轮收到的参数。"""

    def __init__(self, text: str) -> None:
        self._text = text
        self.calls: list[dict[str, Any]] = []

    async def run(self, **kwargs: Any) -> AgentResult:
        self.calls.append(kwargs)
        return AgentResult(text=self._text)


class _FakeTTS:
    """记录被合成过哪些文本；``audio=None`` 模拟合成失败。"""

    def __init__(self, audio: bytes | None = b"RIFFxxxx") -> None:
        self.audio = audio
        self.calls: list[str] = []

    async def synthesize(self, text: str) -> bytes | None:
        self.calls.append(text)
        return self.audio


def _pipeline(agent: Any, tts: Any) -> tuple[Pipeline, ListReplyChannel]:
    channel = ListReplyChannel()
    pipeline = Pipeline(
        agent=agent,
        memory=SessionMemory(MemoryConfig()),
        gate=SessionGate(),
        channel=channel,
        reply_cfg=ReplyConfig(chunk_interval_s=0.0),
        bot_cfg=BotConfig(),
        tts=tts,
    )
    return pipeline, channel


async def test_pipeline_sends_voice_when_model_asks() -> None:
    tts = _FakeTTS()
    pipeline, channel = _pipeline(_StubAgent("银灰精二要四枚近卫双芯片\n[[语音]]"), tts)

    await pipeline.handle(make_ctx(text="用语音说银灰精二要什么"))

    # 语音成功就只发语音：同一句话不再重复发文字，标记也不能泄漏进正文
    assert [t for t in channel.sent if t.strip()] == []
    assert len(channel.voices) == 1
    assert tts.calls == ["银灰精二要四枚近卫双芯片"]


async def test_pipeline_skips_voice_without_marker() -> None:
    """没写标记就不合成：语音是按字符计费的，不能每轮都试。"""
    tts = _FakeTTS()
    pipeline, channel = _pipeline(_StubAgent("银灰精二要四枚近卫双芯片"), tts)

    await pipeline.handle(make_ctx(text="银灰精二材料"))

    assert channel.voices == []
    assert tts.calls == []


async def test_pipeline_still_replies_when_tts_fails() -> None:
    """合成失败只影响语音：正文照发，用户不该觉得这条回复坏了。"""
    tts = _FakeTTS(audio=None)
    pipeline, channel = _pipeline(_StubAgent("银灰精二要四枚近卫双芯片\n[[语音]]"), tts)

    await pipeline.handle(make_ctx(text="用语音说"))

    assert channel.sent == ["银灰精二要四枚近卫双芯片"]
    assert channel.voices == []


def test_prompt_hides_voice_block_when_disabled() -> None:
    """关掉 TTS 时提示词里不能出现标记写法。

    否则模型会写 ``[[语音]]``，而没人解析它——用户看到四个方括号，
    还会以为机器人坏了。
    """
    from stellar.agent.prompt import build_system_prompt
    from stellar.config import BehaviorConfig

    off = build_system_prompt(BehaviorConfig(), None, kb_ok=True)
    on = build_system_prompt(BehaviorConfig(), None, kb_ok=True, voice_ok=True)

    assert "[[语音]]" not in off
    assert "[[语音]]" in on


# ---------------------------------------------------------------------------
# 语音输入 → 必定语音回复（不靠模型写标记）
# ---------------------------------------------------------------------------


async def test_voice_input_forces_voice_reply() -> None:
    """用户用语音说的，就一定用语音回。

    语音用户多半不方便看屏——回一段纯文字，等于让他再想办法读。
    这条判定在 Pipeline 里做，不交给模型「想不想」。
    """
    agent = _StubAgent("银灰精二要四枚近卫双芯片")
    tts = _FakeTTS()
    pipeline, channel = _pipeline(agent, tts)
    ctx = replace(make_ctx(text="（语音转写）银灰精二要什么"), has_voice=True)

    await pipeline.handle(ctx)

    assert len(channel.voices) == 1, "没写 [[语音]] 也要发语音"
    assert agent.calls[0]["speak"] is True, "模型要知道这条会被念出来"


async def test_text_input_does_not_force_voice() -> None:
    """打字来的消息不强制语音：他不一定想听，外放还会打扰旁人。"""
    agent = _StubAgent("银灰精二要四枚近卫双芯片")
    tts = _FakeTTS()
    pipeline, channel = _pipeline(agent, tts)

    await pipeline.handle(make_ctx(text="银灰精二要什么"))

    assert channel.voices == []
    assert agent.calls[0]["speak"] is False


async def test_voice_input_without_tts_stays_text() -> None:
    """TTS 没开时不做这个承诺：没能力就别假装，正文照常发。"""
    agent = _StubAgent("银灰精二要四枚近卫双芯片")
    pipeline, channel = _pipeline(agent, None)
    ctx = replace(make_ctx(text="（语音转写）银灰精二要什么"), has_voice=True)

    await pipeline.handle(ctx)

    assert channel.sent == ["银灰精二要四枚近卫双芯片"]
    assert channel.voices == []
    assert agent.calls[0]["speak"] is False


# ---------------------------------------------------------------------------
# Amiya-TTS（GPT-SoVITS）：POST /tts，JSON 入参
# ---------------------------------------------------------------------------

_REF = "voices/amiya_01.wav"
_PROMPT = "真是太好了。今后我们同行的路还很长，所以，请您多多关照！"


def _amiya(reply: Any = None, *, error: BaseException | None = None, **kwargs: Any) -> tuple[AmiyaTTS, list]:
    seen: list[dict[str, Any]] = []

    async def poster(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> Any:
        seen.append({"url": url, "headers": headers, "payload": payload, "timeout": timeout})
        if error is not None:
            raise error
        return reply

    return (
        AmiyaTTS(base_url="http://10.0.0.8:9880", ref_audio_path=_REF, prompt_text=_PROMPT, poster=poster, **kwargs),
        seen,
    )


async def test_amiya_payload_matches_service_contract() -> None:
    client, seen = _amiya(FakeReply(200, b"RIFF....WAVE"))
    audio = await client.synthesize("博士，欢迎回来。")

    assert audio == b"RIFF....WAVE"
    body = seen[0]["payload"]
    assert seen[0]["url"] == "http://10.0.0.8:9880/tts"
    assert body == {
        "text": "博士，欢迎回来。",
        "text_lang": "zh",
        "ref_audio_path": _REF,
        "prompt_text": _PROMPT,
        "prompt_lang": "zh",
        "text_split_method": "cut5",
        "media_type": "wav",
    }
    assert seen[0]["headers"]["Content-Type"] == "application/json"


async def test_amiya_truncates_to_max_chars() -> None:
    client, seen = _amiya(FakeReply(200, b"RIFFxxxx"), max_chars=3)
    await client.synthesize("一二三四五")

    assert seen[0]["payload"]["text"] == "一二三"


async def test_amiya_rejects_non_wav() -> None:
    client, _ = _amiya(FakeReply(200, b"<html>oops</html>"))
    assert await client.synthesize("你好") is None


async def test_amiya_handles_service_error() -> None:
    client, _ = _amiya(FakeReply(500, b"synth failed"))
    assert await client.synthesize("你好") is None


async def test_amiya_timeout_returns_none() -> None:
    client, _ = _amiya(error=TimeoutError())
    assert await client.synthesize("你好") is None


async def test_amiya_skips_when_reference_missing() -> None:
    """缺参考音或参考文本时不发请求：那样合成出来的是乱音。"""
    seen: list[Any] = []

    async def poster(*args: Any) -> Any:
        seen.append(args)
        return FakeReply(200, b"RIFFxxxx")

    no_ref = AmiyaTTS(base_url="http://x", ref_audio_path="", prompt_text="x", poster=poster)
    no_prompt = AmiyaTTS(base_url="http://x", ref_audio_path=_REF, prompt_text="", poster=poster)
    assert await no_ref.synthesize("你好") is None
    assert await no_prompt.synthesize("你好") is None
    assert seen == []


# ---------------------------------------------------------------------------
# IndexTTS-2.5（ModelVerse）：异步任务 submit → status → 下载
# ---------------------------------------------------------------------------

_MV_KWARGS: dict[str, Any] = {"base_url": "https://api.modelverse.cn", "voice_id": "v-123"}


def _json_reply(payload: dict[str, Any], status: int = 200) -> FakeReply:
    return FakeReply(status, json.dumps(payload).encode())


def _mv(
    *,
    submit: Any = None,
    statuses: list[Any] | None = None,
    audio: bytes = b"RIFF....WAVE",
    **kwargs: Any,
) -> tuple[ModelVerseTTS, dict[str, list[Any]]]:
    """构造一个三通道（提交 / 轮询 / 下载）都能观察的客户端。"""
    seen: dict[str, list[Any]] = {"post": [], "get": [], "fetch": []}
    queue = list(statuses or [])

    async def poster(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> Any:
        seen["post"].append({"url": url, "headers": headers, "payload": payload, "timeout": timeout})
        return submit if submit is not None else _json_reply({"output": {"task_id": "t-1"}})

    async def getter(url: str, headers: dict[str, str], timeout: float) -> Any:
        seen["get"].append({"url": url, "headers": headers})
        return queue.pop(0) if queue else _json_reply({"output": {"task_status": "Success", "urls": []}})

    async def fetcher(url: str, timeout: float) -> bytes:
        seen["fetch"].append(url)
        return audio

    async def sleeper(_seconds: float) -> None:
        return None

    client = ModelVerseTTS(
        "sk-mv",
        poster=poster,
        getter=getter,
        fetcher=fetcher,
        sleep=sleeper,
        **{**_MV_KWARGS, **kwargs},
    )
    return client, seen


async def test_modelverse_submit_payload_and_download() -> None:
    """提交体按平台契约：model / input.text / parameters.voice；音频从 urls 下载。"""
    client, seen = _mv(statuses=[_json_reply({"output": {"task_status": "Success", "urls": ["https://cdn/x.wav"]}})])
    audio = await client.synthesize("博士，欢迎回来。")

    assert audio == b"RIFF....WAVE"
    post = seen["post"][0]
    assert post["url"] == "https://api.modelverse.cn/v1/tasks/submit"
    assert post["headers"]["Authorization"] == "Bearer sk-mv"
    assert post["payload"] == {
        "model": "IndexTTS-2.5",
        "input": {"text": "博士，欢迎回来。"},
        "parameters": {
            "voice": {"source": "preset", "voice_id": "v-123"},
            "language": "ZH",
            "speed": 1.0,
        },
    }
    assert seen["get"][0]["url"] == "https://api.modelverse.cn/v1/tasks/status?task_id=t-1"
    assert seen["fetch"] == ["https://cdn/x.wav"]


async def test_modelverse_accepts_base_url_with_v1() -> None:
    """base_url 填到 /v1 时不能再拼一层：文档里的端点就带 /v1。"""
    client, seen = _mv(
        base_url="https://api.modelverse.cn/v1",
        statuses=[_json_reply({"output": {"task_status": "Success", "urls": ["https://cdn/a.wav"]}})],
    )
    await client.synthesize("你好")
    assert seen["post"][0]["url"] == "https://api.modelverse.cn/v1/tasks/submit"
    assert seen["get"][0]["url"] == "https://api.modelverse.cn/v1/tasks/status?task_id=t-1"


def test_voice_admin_accepts_base_url_with_v1() -> None:
    admin, calls = _admin([FakeReply(200, b'{"list":[]}')], base_url="https://api.modelverse.cn/v1")
    admin.list()
    assert calls[0]["url"] == "https://api.modelverse.cn/v1/audio/voice/list"


async def test_modelverse_polls_until_success() -> None:
    """Pending / Running 期间继续轮询，拿到 Success 才下载。"""
    client, seen = _mv(
        statuses=[
            _json_reply({"output": {"task_status": "Pending"}}),
            _json_reply({"output": {"task_status": "Running"}}),
            _json_reply({"output": {"task_status": "Success", "urls": ["https://cdn/y.wav"]}}),
        ]
    )
    assert await client.synthesize("你好") == b"RIFF....WAVE"
    assert len(seen["get"]) == 3
    assert seen["fetch"] == ["https://cdn/y.wav"]


async def test_modelverse_failure_state_returns_none() -> None:
    client, seen = _mv(statuses=[_json_reply({"output": {"task_status": "Failure", "error_message": "bad"}})])
    assert await client.synthesize("你好") is None
    assert seen["fetch"] == []


async def test_modelverse_submit_rejected_returns_none() -> None:
    """401 / 400 在提交阶段就结束，不进入轮询。"""
    client, seen = _mv(submit=FakeReply(401, b'{"error":{"message":"auth"}}'))
    assert await client.synthesize("你好") is None
    assert seen["get"] == []


async def test_modelverse_status_http_error_returns_none() -> None:
    client, _ = _mv(statuses=[FakeReply(500, b"oops")])
    assert await client.synthesize("你好") is None


async def test_modelverse_rejects_non_wav() -> None:
    client, _ = _mv(
        audio=b"<html></html>",
        statuses=[_json_reply({"output": {"task_status": "Success", "urls": ["https://cdn/z"]}})],
    )
    assert await client.synthesize("你好") is None


async def test_modelverse_skips_without_key_or_voice() -> None:
    """缺 key 或缺音色时不发请求——平台只会回 4xx，白花一次往返。"""
    no_voice, seen_voice = _mv(voice_id="")
    assert await no_voice.synthesize("你好") is None
    assert seen_voice["post"] == []

    no_key = ModelVerseTTS("", poster=None, getter=None, fetcher=None, **_MV_KWARGS)
    assert await no_key.synthesize("你好") is None


async def test_modelverse_truncates_to_max_chars() -> None:
    client, seen = _mv(
        max_chars=3,
        statuses=[_json_reply({"output": {"task_status": "Success", "urls": ["https://cdn/a"]}})],
    )
    await client.synthesize("一二三四五")
    assert seen["post"][0]["payload"]["input"]["text"] == "一二三"


async def test_modelverse_timeout_returns_none() -> None:
    client, _ = _mv(statuses=[], timeout_s=0.05)

    async def slow_get(*_args: Any) -> Any:
        await asyncio.sleep(1.0)
        return _json_reply({"output": {"task_status": "Pending"}})

    client._get = slow_get  # 只为验证总预算生效
    assert await client.synthesize("你好") is None


# ---------------------------------------------------------------------------
# IndexTTS-2.5 音色管理（控制台）：上传参考音 → 登记音色
# ---------------------------------------------------------------------------


def _admin(
    responses: list[Any] | None = None, **kwargs: Any
) -> tuple[ModelVerseVoiceAdmin, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []
    queue = list(responses or [])

    def sender(method: str, url: str, **params: Any) -> Any:
        calls.append({"method": method, "url": url, **params})
        return queue.pop(0) if queue else FakeReply(200, b"{}")

    return ModelVerseVoiceAdmin("sk-mv", sender=sender, **kwargs), calls


def test_voice_admin_lists_preset_and_custom() -> None:
    admin, calls = _admin(
        [
            FakeReply(200, b'{"list":[{"id":"p1","name":"\xe9\xa2\x84\xe8\xae\xbe","kind":"preset"}]}'),
            FakeReply(200, b'{"list":[{"id":"c1","name":"mine","kind":"custom"}]}'),
        ]
    )
    result = admin.list()

    assert [item["id"] for item in result["preset"]] == ["p1"]
    assert [item["id"] for item in result["custom"]] == ["c1"]
    assert [call["params"]["kind"] for call in calls] == ["preset", "custom"]
    assert calls[0]["url"] == "https://api.modelverse.cn/v1/audio/voice/list"
    assert calls[0]["params"]["model"] == "IndexTTS-2.5"
    assert calls[0]["headers"]["Authorization"] == "Bearer sk-mv"


def test_voice_admin_create_uploads_then_registers() -> None:
    admin, calls = _admin(
        [
            FakeReply(200, b'{"id":"asset-1"}'),
            FakeReply(200, b'{"id":"voice-1"}'),
        ]
    )
    created = admin.create("我的音色", b"RIFFxxxx", "ref.wav", 5200)

    assert created == {"id": "voice-1", "name": "我的音色"}
    assert [call["url"].rsplit("/v1/", 1)[-1] for call in calls] == ["files", "audio/voice/upload"]
    assert calls[0]["data"]["purpose"] == "tts:speech_reference:IndexTTS-2.5"
    assert calls[0]["data"]["duration_ms"] == "5200"
    assert calls[0]["files"]["file"][0] == "ref.wav"
    assert calls[1]["json_body"] == {"model": "IndexTTS-2.5", "name": "我的音色", "asset_id": "asset-1"}


def test_voice_admin_clamps_duration() -> None:
    admin, calls = _admin([FakeReply(200, b'{"id":"a"}'), FakeReply(200, b'{"id":"v"}')])
    admin.create("x", b"RIFF", "ref.wav", 999_000)
    assert calls[0]["data"]["duration_ms"] == "30000"


def test_voice_admin_rejects_bad_input() -> None:
    admin, calls = _admin()
    for name, audio, message in (
        ("", b"RIFF", "名称"),
        ("x", b"", "空"),
        ("x" * 65, b"RIFF", "64"),
    ):
        with pytest.raises(ModelVerseVoiceError) as excinfo:
            admin.create(name, audio, "ref.wav", 5000)
        assert message in str(excinfo.value)
    assert calls == []


def test_voice_admin_delete_posts_model_and_id() -> None:
    admin, calls = _admin([FakeReply(200, b'{"success":true}')])
    admin.delete("v-1")
    assert calls[0]["json_body"] == {"model": "IndexTTS-2.5", "id": "v-1"}


def test_voice_admin_surfaces_platform_error() -> None:
    admin, _ = _admin([FakeReply(400, b'{"error":{"type":"invalid_request","message":"name too long"}}')])
    with pytest.raises(ModelVerseVoiceError) as excinfo:
        admin.create("x", b"RIFF", "ref.wav", 5000)
    assert "400" in str(excinfo.value)
    assert "name too long" in str(excinfo.value)


def test_voice_admin_without_key_fails_fast() -> None:
    admin = ModelVerseVoiceAdmin("", sender=lambda *a, **k: FakeReply(200, b"{}"))
    with pytest.raises(ModelVerseVoiceError):
        admin.list()


async def test_pipeline_keeps_text_when_reply_has_images() -> None:
    """图片挂不到语音消息上：有图时仍发文字，否则图直接丢。"""
    tts = _FakeTTS()
    pipeline, channel = _pipeline(
        _StubAgent("立绘是这样\n![立绘](https://example.com/a.png)\n[[语音]]"),
        tts,
    )

    await pipeline.handle(make_ctx(text="用语音说并给我看图"))

    assert any(t.strip() for t in channel.sent)
    assert channel.images and any(channel.images)
    assert len(channel.voices) == 1
