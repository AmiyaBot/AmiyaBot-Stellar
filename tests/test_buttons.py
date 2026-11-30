"""按钮（内联键盘）与按钮回调的离线用例。

两端各测一半：

- 出向：模型写 ``[[选项: A | B]]`` → 剥掉指令、切成行、**只挂在最后一条分片**上；
- 入向：``INTERACTION_CREATE`` 事件体 → 归一化成「用户说了一句话」，会话键与普通消息对齐；
- 归属与有效期：票据记「发给谁、到什么时候」，别人点了/过期了都不进 Agent。

真正的键盘序列化在 ``integrations/qq/chain.py``、发送在 ``integrations/qq/channel.py``
（唯一允许 import amiyabot 的胶水层），这里只验证纯数据部分，因此不需要框架也不需要网络。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import pytest

from stellar.agent import Agent
from stellar.agent.prompt import build_system_prompt
from stellar.config import BehaviorConfig, ReplyConfig
from stellar.conversation.interaction import interaction_session_key, parse_interaction
from stellar.conversation.memory import build_session_key
from stellar.conversation.reply import (
    BUTTON_LABEL_LIMIT,
    CHOICES_PROMPT,
    ListReplyChannel,
    build_button_rows,
    extract_choices,
    send_chunks,
)
from stellar.conversation.tickets import (
    TICKET_EXPIRED,
    TICKET_OK,
    TICKET_OTHER_USER,
    TICKET_UNKNOWN,
    ButtonTicketStore,
)
from stellar.core.contracts import Button, InteractionResponder, RequestContext
from tests.conftest import FakeClock, FakeLLMClient, FakeToolSession, make_ctx, make_tool, text_response

# 群聊按钮回调示例（官方文档「示例 2」）
GROUP_INTERACTION: dict[str, Any] = {
    "application_id": "101984245",
    "chat_type": 1,
    "data": {"resolved": {"button_data": "看野地秘行"}, "type": 11},
    "group_member_openid": "MEMBER_OPENID",
    "group_openid": "GROUP_OPENID",
    "group_id": "GROUP_ID",
    "id": "06915133-7aef-46ed-94f7-c50939e285ae",
    "scene": "group",
    "timestamp": "2026-07-20T21:53:54+08:00",
    "type": 11,
    "version": 1,
}

# 单聊按钮回调示例（官方文档「示例 1」）
C2C_INTERACTION: dict[str, Any] = {
    "application_id": "1904842048",
    "chat_type": 2,
    "data": {"resolved": {"button_data": "confirm:once", "button_id": "allow-once"}, "type": 11},
    "id": "1b13d569-4610-4ab9-bc51-feecc5def6d4",
    "scene": "c2c",
    "type": 11,
    "user_openid": "USER_OPENID",
    "version": 1,
}


# ---------------------------------------------------------------------------
# 出向：解析指令
# ---------------------------------------------------------------------------


def test_no_directive_keeps_text_and_buttons_empty() -> None:
    text, buttons = extract_choices("银灰精二要 18 万龙门币。")

    assert text == "银灰精二要 18 万龙门币。"
    assert buttons == []


def test_directive_is_removed_and_turned_into_buttons() -> None:
    text, buttons = extract_choices("能天使有两套皮肤。\n[[选项: 看野地秘行 | 看城市骑兵]]")

    assert text == "能天使有两套皮肤。"
    assert [button.label for button in buttons] == ["看野地秘行", "看城市骑兵"]
    assert all(button.label == button.data for button in buttons)


def test_directive_supports_fullwidth_colon_and_pipe() -> None:
    _, buttons = extract_choices("选一个吧\n[[选项：图片A｜图片B]]")

    assert [button.data for button in buttons] == ["图片A", "图片B"]


def test_only_last_directive_wins() -> None:
    """一条消息只能挂一个键盘：多组指令取最后一组，但所有指令行都要删干净。"""
    text, buttons = extract_choices("先说一句\n[[选项: 旧A | 旧B]]\n再说一句\n[[选项: 新A | 新B]]")

    assert "旧A" not in text and "新A" not in text
    assert "[[" not in text
    assert [button.data for button in buttons] == ["新A", "新B"]


def test_empty_and_duplicate_options_are_dropped() -> None:
    _, buttons = extract_choices("[[选项: A || A | B]]")

    assert [button.data for button in buttons] == ["A", "B"]


def test_button_count_is_capped() -> None:
    _, buttons = extract_choices("[[选项: A | B | C | D | E]]", limit=3)

    assert [button.data for button in buttons] == ["A", "B", "C"]


def test_limit_zero_strips_directive_without_buttons() -> None:
    """接话路径用 limit=0：指令要删掉（不能发进群），但一个按钮都不要。"""
    text, buttons = extract_choices("接一句\n[[选项: A | B]]", 0)

    assert text == "接一句"
    assert buttons == []


def test_long_option_keeps_full_data_but_truncates_label() -> None:
    option = "看看能天使的野地秘行皮肤立绘"
    _, buttons = extract_choices(f"[[选项: {option}]]")

    assert buttons[0].data == option
    assert len(buttons[0].label) == BUTTON_LABEL_LIMIT


def test_directive_only_leaves_empty_text() -> None:
    text, buttons = extract_choices("[[选项: A | B]]")

    assert text == ""
    assert len(buttons) == 2


def test_directive_accepts_single_brackets_and_trailing_period() -> None:
    """模型偶尔少写一层方括号、或行尾多一个句号：都要认，否则指令会原样发进群。"""
    text, buttons = extract_choices("选一个吧\n[选项: 看A | 看B]。")

    assert text == "选一个吧"
    assert [button.data for button in buttons] == ["看A", "看B"]


def test_button_prompt_is_last_block_and_states_hard_rule() -> None:
    """按钮规则必须放在提示词末尾，并且是「必须用」而不是「可选」。"""
    prompt = build_system_prompt(BehaviorConfig())

    assert "【硬规则】" in prompt
    assert prompt.index("[[选项:") > prompt.index("# 当前知识库状态"), "按钮块要排在知识库说明之后"
    assert prompt.rstrip().endswith("7. 选项文字里不要出现竖线、括号、换行。"), "按钮块必须在最后"


def test_button_prompt_forbids_verb_prefix() -> None:
    """按钮文字只写候选名。示例行一旦带「看」，模型就会照抄——这正是之前的表现。"""
    prompt = build_system_prompt(BehaviorConfig())

    assert "不要加动词" in prompt
    assert "[[选项: 看" not in prompt, "示例本身不能写成「看X」，模型会照抄格式"
    assert "[[选项: 野地秘行 | 城市骑兵 | 换一批]]" in prompt


def test_button_prompt_absent_in_join_mode() -> None:
    prompt = build_system_prompt(BehaviorConfig(), mode="join")

    assert "【硬规则】" not in prompt


def test_button_rows_layout() -> None:
    buttons = [Button(label=f"B{index}", data=f"B{index}") for index in range(5)]

    rows = build_button_rows(buttons, columns=3)

    assert [len(row) for row in rows] == [3, 2]
    assert [[button.label for button in row] for row in rows] == [["B0", "B1", "B2"], ["B3", "B4"]]


def test_button_rows_clamp_columns_to_platform_limit() -> None:
    """平台一行最多 5 个：配置写成 9 也要夹到 5。"""
    buttons = [Button(label=f"B{index}", data=f"B{index}") for index in range(10)]

    rows = build_button_rows(buttons, columns=9)

    assert [len(row) for row in rows] == [5, 5]


def test_button_rows_respect_max_rows() -> None:
    buttons = [Button(label=f"B{index}", data=f"B{index}") for index in range(10)]

    rows = build_button_rows(buttons, columns=1, max_rows=2)

    assert len(rows) == 2


async def test_send_chunks_attaches_buttons_only_to_last_chunk() -> None:
    channel = ListReplyChannel()
    rows = build_button_rows([Button(label="A", data="A")], columns=3)

    await send_chunks(channel, make_ctx(), ["第一段", "第二段"], 0.0, buttons=rows)

    assert channel.buttons[0] == []
    assert channel.buttons[1] == [[Button(label="A", data="A")]]


# ---------------------------------------------------------------------------
# 出向：Pipeline 全链路
# ---------------------------------------------------------------------------


class _SearchSession(FakeToolSession):
    pass


def _agent(make_agent: Callable[..., Agent], llm: FakeLLMClient) -> Agent:
    tool = make_tool("amiya", "search", "搜索")
    return make_agent(llm, [FakeToolSession("amiya", [tool], {"search": "皮肤：野地秘行 / 城市骑兵"})])


async def test_pipeline_sends_buttons_on_last_chunk(
    make_agent: Callable[..., Agent],
    make_pipeline: Callable[..., Any],
) -> None:
    """模型给出选项 → 指令不进正文、不落记忆，按钮挂在最后一条消息上。"""
    llm = FakeLLMClient([text_response("能天使有两套皮肤。\n[[选项: 看野地秘行 | 看城市骑兵]]")])
    channel = ListReplyChannel()
    pipeline = make_pipeline(_agent(make_agent, llm), channel=channel)

    await pipeline.handle(make_ctx(text="能天使皮肤"))

    assert channel.sent == ["能天使有两套皮肤。"]
    assert [button.data for button in channel.sent_buttons] == ["看野地秘行", "看城市骑兵"]
    assert "[[" not in channel.joined

    history = pipeline.memory.snapshot(make_ctx(text="能天使皮肤").session_key)
    assert "[[" not in "".join(message.content for message in history)


async def test_pipeline_buttons_disabled_by_config(
    make_agent: Callable[..., Agent],
    make_pipeline: Callable[..., Any],
) -> None:
    """``reply.buttons_enabled=false`` 时只剥指令、不发按钮（留纯文本）。"""
    llm = FakeLLMClient([text_response("能天使有两套皮肤。\n[[选项: 看野地秘行]]")])
    channel = ListReplyChannel()
    pipeline = make_pipeline(
        _agent(make_agent, llm),
        channel=channel,
        reply_cfg=ReplyConfig(buttons_enabled=False),
    )

    await pipeline.handle(make_ctx(text="能天使皮肤"))

    assert channel.sent == ["能天使有两套皮肤。"]
    assert channel.sent_buttons == []


async def test_pipeline_directive_only_uses_prompt(
    make_agent: Callable[..., Agent],
    make_pipeline: Callable[..., Any],
) -> None:
    """只给了按钮没给正文：补一句引导语，按钮照挂（空 markdown 消息平台会拒）。"""
    llm = FakeLLMClient([text_response("[[选项: 看图片A | 看图片B]]")])
    channel = ListReplyChannel()
    pipeline = make_pipeline(_agent(make_agent, llm), channel=channel)

    await pipeline.handle(make_ctx(text="图鉴"))

    assert channel.sent == [CHOICES_PROMPT]
    assert len(channel.sent_buttons) == 2


# ---------------------------------------------------------------------------
# 按钮归属与有效期（票据）
# ---------------------------------------------------------------------------


def test_ticket_belongs_to_the_addressed_user() -> None:
    """票据钉住「发给谁」：本人可点，别人点了判 ``other_user``。"""
    clock = FakeClock()
    store = ButtonTicketStore(ReplyConfig(button_ttl_s=300), clock=clock)
    store.issue("group:G:u1", "u1")

    assert store.check("group:G:u1", "u1") == TICKET_OK
    assert store.check("group:G:u1", "u2") == TICKET_OTHER_USER
    assert store.check("group:G:u9", "u1") == TICKET_UNKNOWN, "别的会话没有票据，不该串门"


def test_ticket_expires_after_ttl() -> None:
    """过期判定以签发时间为起点，刚好卡在边界上也算过期（不差那 0.1s）。"""
    clock = FakeClock()
    store = ButtonTicketStore(ReplyConfig(button_ttl_s=300), clock=clock)
    store.issue("group:G:u1", "u1")

    clock.advance(299.9)
    assert store.check("group:G:u1", "u1") == TICKET_OK

    clock.advance(0.1)
    assert store.check("group:G:u1", "u1") == TICKET_EXPIRED


def test_ticket_skips_owner_check_when_clicker_is_unknown() -> None:
    """事件没带点击者 id 时只判过期：认不出是谁，不该反过来把主人挡在外面。"""
    clock = FakeClock()
    store = ButtonTicketStore(ReplyConfig(button_ttl_s=300), clock=clock)
    store.issue("group:G:u1", "u1")

    assert store.check("group:G:u1", "") == TICKET_OK

    clock.advance(300)
    assert store.check("group:G:u1", "") == TICKET_EXPIRED


def test_ticket_without_ttl_never_expires() -> None:
    """``button_ttl_s=0`` 表示不判过期（主人校验仍然生效）。"""
    clock = FakeClock()
    store = ButtonTicketStore(ReplyConfig(button_ttl_s=0), clock=clock)
    store.issue("group:G:u1", "u1")

    clock.advance(86400)

    assert store.check("group:G:u1", "u1") == TICKET_OK
    assert store.check("group:G:u1", "u2") == TICKET_OTHER_USER


def test_new_ticket_replaces_old_one() -> None:
    """同一会话再问一次：旧按钮立即作废（只认最近那次问你的选择）。"""
    clock = FakeClock()
    store = ButtonTicketStore(ReplyConfig(button_ttl_s=300), clock=clock)
    store.issue("group:G:u1", "u1")
    clock.advance(200)
    store.issue("group:G:u1", "u2")

    assert store.size() == 1
    assert store.check("group:G:u1", "u1") == TICKET_OTHER_USER, "新票已经换了主人"
    clock.advance(200)
    assert store.check("group:G:u1", "u2") == TICKET_OK, "TTL 从新票签发时刻重新计"


def test_ticket_store_is_bounded() -> None:
    """票据表不能无限长：超出上限按最早签发的淘汰。"""
    clock = FakeClock()
    store = ButtonTicketStore(ReplyConfig(button_ttl_s=0), clock=clock, max_entries=2)
    for index in range(5):
        store.issue(f"group:G:u{index}", f"u{index}")

    assert store.size() == 2
    assert store.check("group:G:u0", "u0") == TICKET_UNKNOWN
    assert store.check("group:G:u4", "u4") == TICKET_OK


def test_ticket_drop_revokes_buttons() -> None:
    """``/reset`` 之后旧按钮不该还能点。"""
    store = ButtonTicketStore(ReplyConfig())
    store.issue("group:G:u1", "u1")

    assert store.drop("group:G:u1") is True
    assert store.check("group:G:u1", "u1") == TICKET_UNKNOWN
    assert store.drop("group:G:u1") is False


async def test_pipeline_issues_ticket_for_the_addressed_user(
    make_agent: Callable[..., Agent],
    make_pipeline: Callable[..., Any],
) -> None:
    """按钮真的发出去了才签票，并且票只属于收到回复的那个人。"""
    llm = FakeLLMClient([text_response("能天使有两套皮肤。\n[[选项: 看野地秘行 | 看城市骑兵]]")])
    channel = ListReplyChannel()
    pipeline = make_pipeline(_agent(make_agent, llm), channel=channel)
    ctx = make_ctx(text="能天使皮肤", user_id="u1")

    await pipeline.handle(ctx)

    assert channel.sent_buttons, "先确认按钮确实发出去了"
    assert pipeline.tickets.check(ctx.session_key, "u1") == TICKET_OK
    assert pipeline.tickets.check(ctx.session_key, "u2") == TICKET_OTHER_USER


async def test_pipeline_issues_no_ticket_without_buttons(
    make_agent: Callable[..., Agent],
    make_pipeline: Callable[..., Any],
) -> None:
    """普通回复没有按钮，就没有「等谁选」这回事。"""
    llm = FakeLLMClient([text_response("银灰精二要 18 万龙门币。")])
    pipeline = make_pipeline(_agent(make_agent, llm))
    ctx = make_ctx(text="银灰精二")

    await pipeline.handle(ctx)

    assert pipeline.tickets.size() == 0
    assert pipeline.tickets.check(ctx.session_key, "u1") == TICKET_UNKNOWN


async def test_reset_drops_pending_ticket(
    make_agent: Callable[..., Agent],
    make_pipeline: Callable[..., Any],
) -> None:
    """``/reset`` 之后旧按钮立刻失效（否则会拿着一句旧选项重新开局）。"""
    llm = FakeLLMClient([text_response("能天使有两套皮肤。\n[[选项: 看野地秘行]]")])
    pipeline = make_pipeline(_agent(make_agent, llm))
    ctx = make_ctx(text="能天使皮肤", user_id="u1")
    await pipeline.handle(ctx)
    assert pipeline.tickets.size() == 1

    await pipeline.handle(make_ctx(text="/reset", user_id="u1"))

    assert pipeline.tickets.size() == 0


# ---------------------------------------------------------------------------
# 入向：INTERACTION_CREATE
# ---------------------------------------------------------------------------


def test_parse_group_button_click() -> None:
    click = parse_interaction(GROUP_INTERACTION)

    assert click is not None
    assert click.event_id == "06915133-7aef-46ed-94f7-c50939e285ae"
    assert click.text == "看野地秘行"
    assert click.channel == "group"
    assert click.channel_id == "GROUP_ID"
    assert click.user_id == "MEMBER_OPENID"
    assert click.target_openid == "GROUP_OPENID"


def test_parse_c2c_button_click() -> None:
    click = parse_interaction(C2C_INTERACTION)

    assert click is not None
    assert click.channel == "direct"
    assert click.channel_id == ""
    assert click.user_id == "USER_OPENID"
    assert click.target_openid == "USER_OPENID"


def test_group_click_session_key_matches_message_path() -> None:
    """点了按钮必须接上刚才那段对话：会话键与普通群消息完全一致。"""
    click = parse_interaction(GROUP_INTERACTION)
    assert click is not None

    message_ctx = RequestContext(text="hi", user_id="MEMBER_OPENID", channel="group", channel_id="GROUP_ID")

    assert interaction_session_key(click) == build_session_key(message_ctx) == "group:GROUP_ID:MEMBER_OPENID"


def test_click_falls_back_to_group_openid() -> None:
    """事件里可能没有 group_id，回落 group_openid（与消息路径同一套规则）。"""
    payload = {**GROUP_INTERACTION}
    payload.pop("group_id")

    click = parse_interaction(payload)

    assert click is not None
    assert click.channel_id == "GROUP_OPENID"


def test_click_infers_chat_type_from_scene() -> None:
    """老事件可能只给 scene 不给 chat_type。"""
    payload = {**GROUP_INTERACTION}
    payload.pop("chat_type")

    click = parse_interaction(payload)

    assert click is not None
    assert click.channel == "group"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"type": 13, "data": {"resolved": {"button_data": "x"}}, "id": "1", "chat_type": 1},
        {"type": 11, "data": {"resolved": {}}, "id": "1", "chat_type": 1, "group_openid": "g"},
        {"type": 11, "data": {"resolved": {"button_data": "x"}}, "chat_type": 1, "group_openid": "g"},
        {**GROUP_INTERACTION, "chat_type": 0, "scene": "guild"},
        {**GROUP_INTERACTION, "type": 11, "data": {"resolved": {"button_data": "x"}, "type": 12}},
    ],
)
def test_non_button_interactions_are_ignored(payload: dict[str, Any]) -> None:
    """反馈/授权/缺 id/缺 data/频道场景一律不处理（各自走另一套语义）。"""
    assert parse_interaction(payload) is None


def test_click_text_is_truncated() -> None:
    payload = {**GROUP_INTERACTION, "data": {"resolved": {"button_data": "长" * 500}, "type": 11}}

    click = parse_interaction(payload)

    assert click is not None
    assert len(click.text) <= 200


# ---------------------------------------------------------------------------
# 交互回复器：契约与分发
# ---------------------------------------------------------------------------


class _FakeResponder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Sequence[str], Sequence[Sequence[Button]]]] = []

    async def send_interaction(
        self,
        text: str,
        images: Sequence[str] = (),
        buttons: Sequence[Sequence[Button]] = (),
        at: bool = False,
    ) -> None:
        self.calls.append((text, images, buttons))


def test_fake_responder_matches_protocol() -> None:
    """通道靠这个 ``isinstance`` 分流；普通 Message 没有 ``send_interaction``，不会误判。"""
    assert isinstance(_FakeResponder(), InteractionResponder)

    class _MessageLike:
        async def send(self, chain: Any) -> None: ...

    assert not isinstance(_MessageLike(), InteractionResponder)


async def test_responder_can_be_used_as_raw(
    make_agent: Callable[..., Agent],
    make_pipeline: Callable[..., Any],
) -> None:
    """``raw`` 是交互响应器时，Pipeline 的转发路径不需要任何改动。"""
    llm = FakeLLMClient([text_response("野地秘行是能天使的第一套皮肤。")])
    responder = _FakeResponder()
    ctx = make_ctx(text="看野地秘行")
    ctx.raw = responder
    channel = ListReplyChannel()

    class _DispatchChannel(ListReplyChannel):
        async def send(
            self,
            ctx: RequestContext,
            text: str,
            images: Sequence[str] = (),
            buttons: Sequence[Sequence[Button]] = (),
            at: bool = False,
            proactive: bool = False,
        ) -> None:
            if isinstance(ctx.raw, InteractionResponder):
                await ctx.raw.send_interaction(text, images, buttons, at=at)
                return
            await super().send(ctx, text, images, buttons, at=at)

    pipeline = make_pipeline(_agent(make_agent, llm), channel=_DispatchChannel())

    await pipeline.handle(ctx)

    assert responder.calls and responder.calls[0][0] == "野地秘行是能天使的第一套皮肤。"
    assert channel.sent == [], "交互回复走事件锚点，不再走普通发送"


def test_directive_survives_crlf() -> None:
    """模型偶尔用 CRLF 换行：指令要能认出来，且不能把 \\r 带进正文。"""
    text, buttons = extract_choices("能天使有两套。\r\n[[选项: 看A | 看B]]\r\n")

    assert text == "能天使有两套。"
    assert [button.data for button in buttons] == ["看A", "看B"]
    assert "\r" not in text


def test_directive_with_zero_width_space_is_parsed() -> None:
    """指令里混进 \\u200b 时也要认，且不把零宽字符带进正文。"""
    text, buttons = extract_choices("能天使有两套。\n\u200b\n[[选项: 看A | 看B]]\u200b")

    assert text == "能天使有两套。"
    assert [button.data for button in buttons] == ["看A", "看B"]
    assert "\u200b" not in text
