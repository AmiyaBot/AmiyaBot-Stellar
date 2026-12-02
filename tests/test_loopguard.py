"""机器人互刷熔断：同一人连续点名到阈值就静默。

为什么需要这层：平台标不出所有机器人（第三方框架接入的号常常没有 ``author.bot``），
两个 AI 可以靠「引用 → 被引用 = 点名」互相喂一整天。判据只能落在对话形状上。
"""

from __future__ import annotations

from stellar.conversation.loopguard import IDLE_RESET_S, LOOP_LIMIT, LoopGuard


def _hit(guard: LoopGuard, index: int, *, user: str = "BOT", channel: str = "G1", addressed: bool = True,
         now: float = 1000.0) -> bool:
    return guard.check(channel, user, f"m{index}", addressed=addressed, now=now)


def test_consecutive_mentions_from_same_user_trip_the_guard() -> None:
    guard = LoopGuard()
    results = [_hit(guard, index) for index in range(1, LOOP_LIMIT + 1)]

    assert results[:-1] == [False] * (LOOP_LIMIT - 1), "前几次是正常点名，不能提前静音"
    assert results[-1] is True


def test_same_message_is_counted_once() -> None:
    """``_trig`` 对同一条消息会调两次，重复计数等于把阈值砍半。"""
    guard = LoopGuard(limit=2)

    assert _hit(guard, 1, now=1000.0) is False
    assert _hit(guard, 1, now=1001.0) is False
    assert _hit(guard, 2, now=1002.0) is True


def test_another_speaker_releases_the_guard() -> None:
    """群友一插话就恢复正常：真人追问不该被永久静音。"""
    guard = LoopGuard(limit=2)
    assert _hit(guard, 1) is False
    assert _hit(guard, 2) is True

    assert _hit(guard, 3, user="HUMAN", addressed=False) is False
    assert _hit(guard, 4) is False, "换人说话后重新计数"


def test_plain_chatter_does_not_count() -> None:
    """没点名的话不算：旁听消息再多也不该触发熔断。"""
    guard = LoopGuard(limit=2)

    for index in range(5):
        assert _hit(guard, index, addressed=False) is False


def test_long_idle_resets_the_streak() -> None:
    """隔很久再点名，不背上一小时的旧账。"""
    guard = LoopGuard(limit=2)
    assert _hit(guard, 1, now=1000.0) is False
    assert _hit(guard, 2, now=1000.0 + IDLE_RESET_S + 1) is False


def test_zero_limit_disables_the_guard() -> None:
    guard = LoopGuard(0)
    assert all(_hit(guard, index) is False for index in range(20))


def test_channels_are_independent() -> None:
    guard = LoopGuard(limit=2)
    assert _hit(guard, 1, channel="G1") is False
    assert _hit(guard, 2, channel="G1") is True
    assert _hit(guard, 3, channel="G2") is False
