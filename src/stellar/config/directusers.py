"""私聊用户目录与访问控制：备注、账号归属、白名单/黑名单。"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from stellar.core.logging import get_logger

_log = get_logger(stage="directusers")

DirectAccess = Literal["default", "allow", "block"]
VALID_ACCESS: tuple[DirectAccess, ...] = ("default", "allow", "block")
DirectAccessMode = Literal["all", "allowlist"]
MAX_USER_ID_CHARS = 128


@dataclass
class DirectUser:
    """目录里的一个私聊用户。"""

    user_id: str
    account_id: str = ""
    alias: str = ""
    nickname: str = ""
    access: DirectAccess = "default"
    first_seen_at: float = 0.0
    last_seen_at: float = 0.0
    updated_at: float = 0.0

    @property
    def display_name(self) -> str:
        return self.alias or self.nickname or self.user_id

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "account_id": self.account_id,
            "alias": self.alias,
            "nickname": self.nickname,
            "access": self.access,
            "first_seen_at": self.first_seen_at,
            "last_seen_at": self.last_seen_at,
            "updated_at": self.updated_at,
        }


def direct_users_path(ambient_dir: str | Path) -> Path:
    """目录文件与旁听存档同级：``data/ambient`` → ``data/direct-users.json``。"""
    base = Path(str(ambient_dir or "").strip() or "data/ambient")
    return base.parent / "direct-users.json"


class DirectRegistryError(ValueError):
    """目录输入非法（用户标识为空或 access 取值越界）。"""


class DirectRegistry:
    """线程安全的私聊用户目录；写盘走临时文件 + 原子替换。"""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        touch_persist_interval_s: float = 60.0,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self.path = Path(path).expanduser() if path else None
        self.touch_persist_interval_s = max(0.0, float(touch_persist_interval_s))
        self._now = now_fn or time.time
        self._lock = threading.RLock()
        self._users: dict[str, DirectUser] = {}
        self._last_touch_saved: dict[str, float] = {}
        if self.path is not None:
            self._load()

    def touch(self, user_id: str, *, account_id: str = "", nickname: str = "") -> DirectUser:
        user = self._normalize_user(user_id)
        account = str(account_id or "").strip()
        nick = str(nickname or "").strip()
        now = float(self._now())
        persist = False
        with self._lock:
            existing = self._users.get(user)
            if existing is None:
                entry = DirectUser(
                    user_id=user,
                    account_id=account,
                    nickname=nick,
                    first_seen_at=now,
                    last_seen_at=now,
                    updated_at=now,
                )
                self._users[user] = entry
                self._last_touch_saved[user] = now
                persist = True
            else:
                changed = False
                if account and existing.account_id != account:
                    existing.account_id = account
                    changed = True
                if nick and existing.nickname != nick:
                    existing.nickname = nick
                    changed = True
                existing.last_seen_at = now
                if changed:
                    existing.updated_at = now
                    persist = True
                else:
                    last_saved = self._last_touch_saved.get(user, 0.0)
                    if now - last_saved >= self.touch_persist_interval_s:
                        persist = True
                if persist:
                    self._last_touch_saved[user] = now
                entry = existing
            if persist:
                self._save()
            return replace(entry)

    def set_meta(
        self,
        user_id: str,
        *,
        alias: str | None = None,
        access: str | None = None,
        account_id: str | None = None,
        nickname: str | None = None,
    ) -> DirectUser:
        user = self._normalize_user(user_id)
        target_access: DirectAccess | None = None
        if access is not None:
            value = str(access).strip()
            if value not in VALID_ACCESS:
                raise DirectRegistryError(f"access 只能是 {' / '.join(VALID_ACCESS)}")
            target_access = value  # type: ignore[assignment]
        now = float(self._now())
        with self._lock:
            existing = self._users.get(user)
            if existing is None:
                existing = DirectUser(
                    user_id=user,
                    first_seen_at=now,
                    last_seen_at=now,
                    updated_at=now,
                )
                self._users[user] = existing
            if alias is not None:
                existing.alias = str(alias).strip()
            if target_access is not None:
                existing.access = target_access
            if account_id is not None:
                existing.account_id = str(account_id).strip()
            if nickname is not None:
                existing.nickname = str(nickname).strip()
            existing.updated_at = now
            self._last_touch_saved[user] = now
            self._save()
            return replace(existing)

    def get(self, user_id: str) -> DirectUser | None:
        key = str(user_id or "").strip()
        with self._lock:
            entry = self._users.get(key)
            return replace(entry) if entry is not None else None

    def account_of(self, user_id: str) -> str:
        key = str(user_id or "").strip()
        with self._lock:
            entry = self._users.get(key)
            return entry.account_id if entry is not None else ""

    def display_name(self, user_id: str) -> str:
        key = str(user_id or "").strip()
        with self._lock:
            entry = self._users.get(key)
            return entry.display_name if entry is not None else key

    def list_users(self, *, account_id: str = "") -> list[DirectUser]:
        owner = str(account_id or "").strip()
        with self._lock:
            items = [
                replace(entry)
                for entry in self._users.values()
                if not owner or not entry.account_id or entry.account_id == owner
            ]
        items.sort(key=lambda item: (-item.last_seen_at, -item.updated_at, item.user_id))
        return items

    def is_allowed(self, user_id: str, *, enabled: bool, access_mode: str = "all") -> bool:
        if not enabled:
            return False
        key = str(user_id or "").strip()
        with self._lock:
            entry = self._users.get(key)
            access = entry.access if entry is not None else "default"
        if access == "block":
            return False
        if access_mode == "allowlist":
            return access == "allow"
        return True

    def delete(self, user_id: str) -> bool:
        key = str(user_id or "").strip()
        with self._lock:
            if key not in self._users:
                return False
            self._users.pop(key, None)
            self._last_touch_saved.pop(key, None)
            self._save()
            return True

    def snapshot(self) -> dict[str, DirectUser]:
        with self._lock:
            return {user: replace(entry) for user, entry in self._users.items()}

    # ------------------------------------------------------------------ 内部

    @staticmethod
    def _normalize_user(user_id: str) -> str:
        user = str(user_id or "").strip()
        if not user:
            raise DirectRegistryError("缺少用户标识")
        if len(user) > MAX_USER_ID_CHARS:
            raise DirectRegistryError(f"用户标识过长（上限 {MAX_USER_ID_CHARS} 字符）")
        if any(ch in user for ch in "\r\n\t"):
            raise DirectRegistryError("用户标识不能包含换行或制表符")
        return user

    def _load(self) -> None:
        if self.path is None or not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            _log.warning(f"direct user file skipped path={self.path} err={type(exc).__name__}: {exc}")
            return
        users = raw.get("users") if isinstance(raw, dict) else None
        if not isinstance(users, dict):
            return
        now = float(self._now())
        loaded: dict[str, DirectUser] = {}
        for raw_user, item in users.items():
            if not isinstance(item, dict):
                continue
            try:
                user = self._normalize_user(str(raw_user))
            except DirectRegistryError:
                continue
            access = str(item.get("access") or "default").strip()
            if access not in VALID_ACCESS:
                access = "default"
            loaded[user] = DirectUser(
                user_id=user,
                account_id=str(item.get("account_id") or "").strip(),
                alias=str(item.get("alias") or "").strip(),
                nickname=str(item.get("nickname") or "").strip(),
                access=access,  # type: ignore[arg-type]
                first_seen_at=_stamp(item.get("first_seen_at")),
                last_seen_at=_stamp(item.get("last_seen_at")),
                updated_at=_stamp(item.get("updated_at")),
            )
        self._users = loaded
        # 刚加载的记录视为已落盘，避免紧接着的 touch 立刻再写一遍
        self._last_touch_saved = {user: now for user in loaded}

    def _save(self) -> None:
        if self.path is None:
            return
        payload = {
            "version": 1,
            "users": {user: entry.to_dict() for user, entry in self._users.items()},
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(prefix=".direct-users-", dir=str(self.path.parent), text=True)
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
            _log.warning(f"direct user write failed path={self.path} err={type(exc).__name__}: {exc}")


def _stamp(value: Any) -> float:
    if isinstance(value, int | float) and not isinstance(value, bool):
        return float(value)
    return 0.0


__all__ = [
    "DirectAccess",
    "DirectAccessMode",
    "DirectRegistry",
    "DirectRegistryError",
    "DirectUser",
    "VALID_ACCESS",
    "direct_users_path",
]
