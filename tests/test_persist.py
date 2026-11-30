"""重启后恢复会话记忆与旁听窗口（``memory.persist`` / ``ambient.persist``）。

两件事都必须**带时间闸**：存档读回来时超过了 TTL / 上下文窗口就丢掉，
否则重启后模型会把几小时前的对话当成「刚才」，比空着更糟。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from stellar.config import AmbientConfig, MemoryConfig
from stellar.conversation.ambient import AmbientBuffer, AmbientStore
from stellar.conversation.memory import SessionMemory, SessionStore
from stellar.core.contracts import RequestContext


class _Clock:
    """可控单调时钟（不用 sleep 就能测节流与过期）。"""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------------------
# 会话记忆
# ---------------------------------------------------------------------------


def test_session_survives_restart(tmp_path: Path) -> None:
    """同一目录换一个进程实例，上一轮的问答要能读回来。"""
    mem = SessionMemory(MemoryConfig(), clock=_Clock(), store=SessionStore(tmp_path))
    mem.append("group:1:a", "银灰精二要什么", "三个聚合剂")

    restarted = SessionMemory(MemoryConfig(), clock=_Clock(), store=SessionStore(tmp_path))
    history = restarted.snapshot("group:1:a")

    assert [(item.role, item.content) for item in history] == [
        ("user", "银灰精二要什么"),
        ("assistant", "三个聚合剂"),
    ]


def test_session_expired_file_is_dropped(tmp_path: Path) -> None:
    """超过 idle_ttl_s 的存档不恢复：几小时前的对话不能当「刚才」。"""
    store = SessionStore(tmp_path)
    _write_json(
        store.path("group:1:a"),
        {
            "key": "group:1:a",
            "saved_at": time.time() - 7200,
            "turns": [{"role": "user", "content": "很久以前的话"}],
        },
    )

    mem = SessionMemory(MemoryConfig(), clock=_Clock(), store=store)

    assert mem.snapshot("group:1:a") == []
    assert not store.path("group:1:a").exists(), "过期的存档要顺手删掉"


def test_session_reset_deletes_file(tmp_path: Path) -> None:
    """/reset 之后重启也不该把旧对话捞回来。"""
    store = SessionStore(tmp_path)
    mem = SessionMemory(MemoryConfig(), clock=_Clock(), store=store)
    mem.append("group:1:a", "问", "答")

    assert mem.reset("group:1:a") is True
    assert not store.path("group:1:a").exists()


# ---------------------------------------------------------------------------
# 旁听窗口
# ---------------------------------------------------------------------------


def _ctx(text: str, user_id: str = "u1", nickname: str = "阿明") -> RequestContext:
    return RequestContext(text=text, user_id=user_id, nickname=nickname, channel="group", channel_id="g1")


def test_ambient_survives_restart(tmp_path: Path) -> None:
    """重启后窗口里还是那几条，顺序、发言人、机器人自己的话都在。"""
    cfg = AmbientConfig()
    clock = _Clock()
    buf = AmbientBuffer(cfg, clock=clock, store=AmbientStore(tmp_path))

    buf.push("g1", _ctx("在吗"))
    clock.advance(3)
    buf.push_self("g1", "在的", name="阿米娅")
    clock.advance(3)
    buf.push("g1", _ctx("银灰精二"))

    restarted = AmbientBuffer(cfg, clock=_Clock(), store=AmbientStore(tmp_path))
    entries = restarted.recent("g1")

    assert [item.ctx.text for item in entries] == ["在吗", "在的", "银灰精二"]
    assert entries[1].is_self is True
    assert entries[0].ctx.nickname == "阿明"


def test_ambient_drops_stale_entries(tmp_path: Path) -> None:
    """超过 context_window_s 的条目丢弃：重启后不能拿半小时前的话题接话。"""
    store = AmbientStore(tmp_path)
    _write_json(
        store.path("g1"),
        {
            "group_id": "g1",
            "saved_at": time.time() - 1200,
            "entries": [{"ago_s": 0, "text": "很久以前", "user_id": "u1"}],
        },
    )

    buf = AmbientBuffer(AmbientConfig(), clock=_Clock(), store=store)

    assert buf.recent("g1") == []


def test_ambient_save_is_throttled(tmp_path: Path) -> None:
    """同群 2 秒内只写一次：群刷屏时不能每条消息都落盘。"""
    store = AmbientStore(tmp_path)
    clock = _Clock()
    buf = AmbientBuffer(AmbientConfig(), clock=clock, store=store)

    buf.push("g1", _ctx("第一句"))
    first = json.loads(store.path("g1").read_text(encoding="utf-8"))
    buf.push("g1", _ctx("第二句"))
    second = json.loads(store.path("g1").read_text(encoding="utf-8"))

    assert len(first["entries"]) == 1
    assert len(second["entries"]) == 1, "2 秒内的第二次 push 不该落盘"

    clock.advance(3)
    buf.push("g1", _ctx("第三句"))
    third = json.loads(store.path("g1").read_text(encoding="utf-8"))

    assert len(third["entries"]) == 3, "过了节流窗口要把累积的一起写进去"
