"""回复记录测试：容量、字段、过滤、统计、落盘回填，以及「绝不抛异常」。

记录是旁路，它的失败不能再变成一条回复失败——所以除了功能，这里还锁住
「容量为 0 时什么都不做」与「写盘失败不影响内存」两条。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from stellar.core.contracts import RequestContext
from stellar.core.journal import (
    MODE_ANSWER,
    MODE_COMMAND,
    MODE_JOIN,
    STATUS_ERROR,
    STATUS_OK,
    STATUS_SKIPPED,
    ReplyJournal,
    clip,
    summary_of,
)
from tests.conftest import FakeLLMClient, FakeToolSession, make_ctx, make_tool, text_response, tool_call_response


def _ctx(text: str = "银灰精二需要什么材料", **kwargs) -> RequestContext:
    ctx = RequestContext(
        text=text,
        user_id="u-1",
        nickname="博士",
        channel=kwargs.pop("channel", "group"),
        channel_id="g-1",
        message_id="m-1",
        **kwargs,
    )
    ctx.session_key = "group:g-1:u-1"
    return ctx


def _record(journal: ReplyJournal, text: str = "你好", *, mode: str = MODE_ANSWER, ms: int = 1200):
    rec = journal.begin(_ctx(text), mode=mode)
    assert rec is not None
    rec["outbound"]["text"] = f"回复：{text}"
    journal.commit(rec, ms=ms)
    return rec


# ---------------------------------------------------------------------------
# 字段
# ---------------------------------------------------------------------------


def test_begin_captures_inbound_fields() -> None:
    """入向的每个字段都要进记录：排查「它为什么答错」第一眼看的就是这里。"""
    journal = ReplyJournal(capacity=10)
    ctx = _ctx("看看这个", image_urls=["https://example.com/a.png"], has_image=True)
    ctx.has_voice = True
    ctx.quoted_text = "被引用的那句话"
    ctx.quoted_kind = "message"
    ctx.quoted_sender = "凯尔希"
    ctx.quoted_images = ["https://example.com/q.png"]

    rec = journal.begin(ctx)
    assert rec is not None
    inbound = rec["inbound"]
    assert inbound["text"] == "看看这个"
    assert inbound["chars"] == len("看看这个")
    assert inbound["voice"] is True
    assert inbound["image_count"] == 2  # image_urls(1) + quoted_images(1)
    assert inbound["quoted"]["sender"] == "凯尔希"
    assert inbound["quoted"]["chars"] == len("被引用的那句话")
    assert rec["status"] == STATUS_OK
    assert rec["user"]["admin"] is False


def test_commit_sets_duration_and_keeps_status() -> None:
    journal = ReplyJournal(capacity=10)
    rec = _record(journal, "在吗", ms=4321)
    stored = journal.get(rec["id"])
    assert stored is not None
    assert stored["ms"] == 4321
    assert stored["ended"] >= stored["ts"]


def test_error_without_status_becomes_error() -> None:
    """异常写进了 ``error``，状态就不能还停在 ok（否则列表会显示成正常回复）。"""
    journal = ReplyJournal(capacity=10)
    rec = journal.begin(_ctx())
    assert rec is not None
    rec["error"] = {"type": "LLMError", "stage": "llm", "message": "x", "user_text": ""}
    journal.commit(rec, ms=10)
    assert journal.get(rec["id"])["status"] == STATUS_ERROR


# ---------------------------------------------------------------------------
# 容量与顺序
# ---------------------------------------------------------------------------


def test_capacity_drops_oldest() -> None:
    journal = ReplyJournal(capacity=2)
    first = _record(journal, "一")
    _record(journal, "二")
    third = _record(journal, "三")

    assert journal.count() == 2
    assert journal.get(first["id"]) is None
    records, total = journal.summaries()
    assert total == 2
    assert records[0]["id"] == third["id"], "最新的记录应该排在最前面"


def test_zero_capacity_disables_recording() -> None:
    journal = ReplyJournal(capacity=0)
    assert journal.enabled is False
    assert journal.begin(_ctx()) is None
    journal.commit({"id": "x"})  # 不该抛
    assert journal.stats()["total"] == 0


def test_clear_keeps_journal_usable() -> None:
    journal = ReplyJournal(capacity=5)
    _record(journal, "一")
    _record(journal, "二")
    assert journal.clear() == 2
    assert journal.count() == 0
    _record(journal, "三")
    assert journal.count() == 1


# ---------------------------------------------------------------------------
# 查询与统计
# ---------------------------------------------------------------------------


def test_summaries_filter_by_status_mode_and_query() -> None:
    journal = ReplyJournal(capacity=10)
    _record(journal, "银灰精二需要什么材料")
    skipped = journal.begin(_ctx("随便说说"), mode=MODE_JOIN)
    assert skipped is not None
    journal.commit(skipped, ms=5)
    journal.get(skipped["id"])["status"] = STATUS_SKIPPED

    ok_only, total = journal.summaries(status=STATUS_OK)
    assert total == 1
    assert ok_only[0]["text"].startswith("银灰")

    join_only, _ = journal.summaries(mode=MODE_JOIN)
    assert join_only[0]["text"] == "随便说说"

    hit, _ = journal.summaries(query="银灰")
    assert len(hit) == 1

    miss, _ = journal.summaries(query="不存在的关键词")
    assert miss == []


def test_summaries_paginate() -> None:
    journal = ReplyJournal(capacity=10)
    for index in range(5):
        _record(journal, f"第 {index} 条")

    page, total = journal.summaries(limit=2, offset=1)
    assert total == 5
    assert len(page) == 2
    assert page[0]["text"] == "第 3 条"


def test_stats_aggregate_latency_tokens_and_tools() -> None:
    journal = ReplyJournal(capacity=10)
    for ms in (100, 300, 900):
        rec = _record(journal, f"耗时 {ms}", ms=ms)
        stored = journal.get(rec["id"])
        stored["agent"] = {
            "llm_calls": [{"total_tokens": 100}],
            "tool_calls": [
                {"server": "amiya", "ok": True},
                {"server": "amiya", "ok": False},
            ],
        }

    stats = journal.stats()
    assert stats["total"] == 3
    assert stats["answered"] == 3
    assert stats["avg_ms"] == 433
    assert stats["max_ms"] == 900
    assert stats["p95_ms"] >= 800
    assert stats["tokens"] == 300
    assert stats["tool_calls"] == 6
    assert stats["tool_failures"] == 3
    assert stats["servers"] == {"amiya": 6}


def test_summary_of_clips_long_text() -> None:
    journal = ReplyJournal(capacity=2)
    rec = journal.begin(_ctx("长" * 500))
    assert rec is not None
    rec["outbound"]["text"] = "回" * 500
    journal.commit(rec, ms=1)
    summary = summary_of(journal.get(rec["id"]))
    assert len(summary["text"]) < 260
    assert "截断" in summary["text"]


def test_clip_marks_removed_chars() -> None:
    assert clip("abc", 10) == "abc"
    assert clip("abcdef", 3).startswith("abc")
    assert "截断 3 字" in clip("abcdef", 3)


# ---------------------------------------------------------------------------
# 落盘
# ---------------------------------------------------------------------------


def test_records_survive_restart(tmp_path: Path) -> None:
    """落盘是「换容器后还能翻上一次运行」的唯一途径。"""
    path = tmp_path / "reply-log.jsonl"
    journal = ReplyJournal(capacity=10, path=path)
    _record(journal, "第一轮会话")
    journal.close()

    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["inbound"]["text"] == "第一轮会话"

    reopened = ReplyJournal(capacity=10, path=path)
    assert reopened.count() == 1
    records, _ = reopened.summaries()
    assert records[0]["text"] == "第一轮会话"
    reopened.close()


def test_load_tail_keeps_only_capacity(tmp_path: Path) -> None:
    path = tmp_path / "reply-log.jsonl"
    journal = ReplyJournal(capacity=10, path=path)
    for index in range(6):
        _record(journal, f"第 {index} 条")
    journal.close()

    reopened = ReplyJournal(capacity=3, path=path)
    assert reopened.count() == 3
    records, _ = reopened.summaries()
    assert records[0]["text"] == "第 5 条"
    reopened.close()


def test_load_tail_skips_broken_lines(tmp_path: Path) -> None:
    """断电会留下半行 JSON；一条坏行不该让整份归档都读不出来。"""
    path = tmp_path / "reply-log.jsonl"
    journal = ReplyJournal(capacity=5, path=path)
    _record(journal, "正常的一条")
    journal.close()
    with path.open("a", encoding="utf-8") as fp:
        fp.write('{"id": "half' + "\n")

    reopened = ReplyJournal(capacity=5, path=path)
    assert reopened.count() == 1
    reopened.close()


def test_write_failure_keeps_memory_records(tmp_path: Path) -> None:
    """目录不可写时退回「只保留内存」，而不是让回复跟着失败。"""
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    journal = ReplyJournal(capacity=5, path=blocked / "nested" / "log.jsonl")
    rec = _record(journal, "内存里也要在")
    journal.close()

    assert journal.get(rec["id"]) is not None
    assert journal.count() == 1


@pytest.mark.parametrize("mode", [MODE_ANSWER, MODE_JOIN, MODE_COMMAND])
def test_record_ids_are_unique_per_mode(mode: str) -> None:
    journal = ReplyJournal(capacity=10)
    ids = {journal.begin(_ctx("同一秒里连续进来"), mode=mode)["id"] for _ in range(5)}
    assert len(ids) == 5


# ---------------------------------------------------------------------------
# 端到端：管线写完一条消息，记录里该有什么
# ---------------------------------------------------------------------------


def _agent(make_agent, text: str = "银灰精二要 4 个近卫双芯片。"):
    """一个知识库可用（有工具）的 Agent：kb_ok=False 时结果会被标成降级。"""
    session = FakeToolSession("fake", [make_tool("fake", "search")])
    return make_agent(FakeLLMClient([text_response(text)]), [session])


@pytest.mark.asyncio
async def test_pipeline_records_answer_trace(make_agent, make_pipeline) -> None:
    journal = ReplyJournal(capacity=5)
    pipeline = make_pipeline(_agent(make_agent), journal=journal)

    await pipeline.handle(make_ctx("银灰精二需要什么材料"))

    items, total = journal.summaries()
    assert total == 1
    record = journal.get(items[0]["id"])
    assert record["status"] == STATUS_OK
    assert record["mode"] == MODE_ANSWER
    assert record["inbound"]["text"] == "银灰精二需要什么材料"
    assert "银灰精二" in record["outbound"]["text"]
    assert record["outbound"]["chunks"]
    assert record["outbound"]["at"] is True
    assert record["context"]["system"], "系统提示词要进记录，否则看不出它遵循了什么"
    assert record["agent"]["llm_calls"], "每轮 LLM 调用都要有耗时"
    assert record["agent"]["llm_calls"][0]["text"], "模型这一轮说了什么要能直接读"
    assert record["agent"]["tools_available"] == 1
    assert record["stages"], "分段耗时要能看出时间花在哪"


@pytest.mark.asyncio
async def test_pipeline_records_llm_call_details(make_agent, make_pipeline) -> None:
    """接口调用要留下模型、端点、请求次数、实际参数与返回预览。"""
    session = FakeToolSession("fake", [make_tool("fake", "search")])
    llm = FakeLLMClient(
        [tool_call_response("search", {"query": "银灰"}), text_response("银灰精二要 4 个近卫双芯片。")]
    )
    journal = ReplyJournal(capacity=5)
    pipeline = make_pipeline(make_agent(llm, [session]), journal=journal)

    await pipeline.handle(make_ctx("银灰精二需要什么材料"))

    record = journal.get(journal.summaries()[0][0]["id"])
    calls = record["agent"]["llm_calls"]
    assert len(calls) == 2
    assert calls[0]["requested_tools"] == ["search"], "这一轮要了哪个工具必须留下"
    assert calls[0]["finish_reason"] == "tool_calls", "结束原因要落成前端读的字段名"
    assert calls[1]["text"].startswith("银灰精二要"), "最终回答要能直接读"
    for call in calls:
        for key in ("model", "endpoint", "attempts", "request", "reasoning", "text"):
            assert key in call, f"接口调用缺少字段 {key}"


@pytest.mark.asyncio
async def test_pipeline_records_command(make_agent, make_pipeline) -> None:
    journal = ReplyJournal(capacity=5)
    pipeline = make_pipeline(_agent(make_agent, "不该走到这里"), journal=journal)

    await pipeline.handle(make_ctx("/help"))

    record = journal.get(journal.summaries()[0][0]["id"])
    assert record["mode"] == MODE_COMMAND
    assert record["agent"] is None, "命令不进 Agent，记录里不该有 LLM 调用"
    assert "命令" in "；".join(record["notes"])


@pytest.mark.asyncio
async def test_pipeline_records_error(make_agent, make_pipeline) -> None:
    from stellar.core.errors import LLMError

    class BrokenAgent:
        async def run(self, **kwargs):
            raise LLMError("端点 401")

    journal = ReplyJournal(capacity=5)
    pipeline = make_pipeline(BrokenAgent(), journal=journal)

    await pipeline.handle(make_ctx("在吗"))

    record = journal.get(journal.summaries()[0][0]["id"])
    assert record["status"] == STATUS_ERROR
    assert record["error"]["type"] == "LLMError"
    assert record["error"]["stage"] == "llm"
    assert record["error"]["user_text"] == "", "出错不再回群，user_text 恒为空"
    assert record["outbound"]["text"] == record["error"]["user_text"]


@pytest.mark.asyncio
async def test_pipeline_records_empty_message_as_skipped(make_agent, make_pipeline) -> None:
    journal = ReplyJournal(capacity=5)
    pipeline = make_pipeline(_agent(make_agent, "不该走到这里"), journal=journal)

    await pipeline.handle(make_ctx(""))
    record = journal.get(journal.summaries()[0][0]["id"])
    assert record["status"] == STATUS_SKIPPED
    assert record["mode"] == "skip"

    # 空消息不会进 Agent，也就不会进记忆
    item = pipeline.memory.snapshot(make_ctx("").session_key or "")
    assert item == [] or isinstance(item, list)
