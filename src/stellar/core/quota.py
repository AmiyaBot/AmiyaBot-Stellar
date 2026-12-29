"""每日对话轮次配额：按会话累计当天轮数，供成本控制的模型降级判断使用。"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from stellar.core.logging import get_logger

_log = get_logger(stage="quota")

# 与 billing 同一口径：跨天按 UTC+8 切，避免凌晨时段与账单日期对不上
_TZ = timezone(timedelta(hours=8))


def quota_path(ambient_dir: str | Path) -> Path:
    """配额文件与旁听存档同级：``data/ambient`` → ``data/chat-quota.json``。"""
    base = Path(str(ambient_dir or "").strip() or "data/ambient")
    return base.parent / "chat-quota.json"


@dataclass(frozen=True)
class QuotaStatus:
    """某个会话当天的配额快照。"""

    channel: str
    scope_id: str
    day: str
    used: int
    enabled: bool
    max_turns: int
    model: str
    downgraded: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "channel": self.channel,
            "scope_id": self.scope_id,
            "day": self.day,
            "used": self.used,
            "enabled": self.enabled,
            "max_turns": self.max_turns,
            "model": self.model,
            "downgraded": self.downgraded,
        }


class ChatQuotaTracker:
    """线程安全的每日轮次计数；只在当前 UTC+8 日期内生效。"""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self.path = Path(path).expanduser() if path else None
        self._now = now_fn or time.time
        self._lock = threading.RLock()
        self._day = ""
        self._counts: dict[str, int] = {}
        if self.path is not None:
            self._load()

    def today(self) -> str:
        return datetime.fromtimestamp(self._now(), _TZ).date().isoformat()

    def count(self, channel: str, scope_id: str) -> int:
        with self._lock:
            self._rollover()
            return self._counts.get(self._key(channel, scope_id), 0)

    def record(self, channel: str, scope_id: str, delta: int = 1) -> int:
        with self._lock:
            self._rollover()
            key = self._key(channel, scope_id)
            value = max(0, self._counts.get(key, 0) + int(delta))
            self._counts[key] = value
            self._save()
            return value

    def reset(self, channel: str, scope_id: str) -> int:
        with self._lock:
            self._rollover()
            key = self._key(channel, scope_id)
            previous = self._counts.pop(key, 0)
            if previous:
                self._save()
            return previous

    def is_downgraded(
        self,
        channel: str,
        scope_id: str,
        *,
        enabled: bool,
        model: str,
        max_turns: int,
    ) -> bool:
        return bool(
            enabled
            and str(model or "").strip()
            and int(max_turns) > 0
            and self.count(channel, scope_id) >= int(max_turns)
        )

    def status(
        self,
        channel: str,
        scope_id: str,
        *,
        enabled: bool = False,
        model: str = "",
        max_turns: int = 0,
    ) -> QuotaStatus:
        with self._lock:
            self._rollover()
            used = self._counts.get(self._key(channel, scope_id), 0)
            return QuotaStatus(
                channel=str(channel),
                scope_id=str(scope_id),
                day=self._day,
                used=used,
                enabled=bool(enabled),
                max_turns=int(max_turns),
                model=str(model or ""),
                downgraded=bool(
                    enabled
                    and str(model or "").strip()
                    and int(max_turns) > 0
                    and used >= int(max_turns)
                ),
            )

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            self._rollover()
            return {"day": self._day, "counts": dict(self._counts)}

    # ------------------------------------------------------------------ 内部

    @staticmethod
    def _key(channel: str, scope_id: str) -> str:
        return f"{str(channel or '').strip()}:{str(scope_id or '').strip()}"

    def _rollover(self) -> None:
        today = self.today()
        if today == self._day:
            return
        self._day = today
        self._counts = {}

    def _load(self) -> None:
        if self.path is None or not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            _log.warning(f"quota file skipped path={self.path} err={type(exc).__name__}: {exc}")
            return
        if not isinstance(raw, dict):
            return
        day = str(raw.get("day") or "")
        counts = raw.get("counts")
        if day != self.today() or not isinstance(counts, dict):
            # 跨天或坏结构直接丢弃旧计数，当天从头算
            self._day = self.today()
            return
        loaded: dict[str, int] = {}
        for key, value in counts.items():
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                loaded[str(key)] = value
        self._day = day
        self._counts = loaded

    def _save(self) -> None:
        if self.path is None:
            return
        payload = {"day": self._day, "counts": dict(self._counts)}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(prefix=".chat-quota-", dir=str(self.path.parent), text=True)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle, ensure_ascii=False, indent=2)
                    handle.write("\n")
                os.chmod(temp_name, 0o600)
                os.replace(temp_name, self.path)
            except Exception:
                Path(temp_name).unlink(missing_ok=True)
                raise
        except OSError as exc:
            _log.warning(f"quota write failed path={self.path} err={type(exc).__name__}: {exc}")


__all__ = ["ChatQuotaTracker", "QuotaStatus", "quota_path"]
