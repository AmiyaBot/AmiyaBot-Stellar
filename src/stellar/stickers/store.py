"""表情文件、索引与群统计的单一数据源。"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
import time
from collections import Counter
from dataclasses import asdict, fields
from io import BytesIO
from pathlib import Path
from threading import RLock
from typing import Any
from zipfile import ZipFile

from stellar.config.models import StickerConfig
from stellar.core.contracts import StickerFingerprint
from stellar.core.logging import get_logger

from .model import (
    BLOCKED,
    ID_PATTERN,
    LEARNING,
    MEDIA_TYPES,
    PENDING,
    READY,
    STATUSES,
    Sticker,
    normalize_tags,
)

_LOG = get_logger(stage="sticker.store")
_HALF_LIFE = 30 * 86400
_FIELDS = {field.name for field in fields(Sticker)}


def _json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, indent=2).encode()


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp_path = Path(handle.name)
        try:
            handle.write(content)
            handle.close()
            os.replace(temp_path, path)
        finally:
            temp_path.unlink(missing_ok=True)


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as exc:
        _LOG.warning("sticker read failed file=%s error=%s", path.name, type(exc).__name__)
        return default


def _fingerprint(raw: dict[str, Any]) -> StickerFingerprint | None:
    try:
        color = bytes.fromhex(raw["color"])
        phash, dhash = int(raw["phash"], 16), int(raw["dhash"], 16)
        aspect = float(raw["aspect"])
        if len(color) != 48 or aspect <= 0 or not (0 <= phash < 2**256 and 0 <= dhash < 2**256):
            return None
        return StickerFingerprint(phash, dhash, color, aspect, 0, 0, 1)
    except (KeyError, TypeError, ValueError):
        return None


def _group_file(group_id: str) -> str:
    return hashlib.sha256(group_id.encode()).hexdigest() + ".json"


def _decayed(group: dict[str, Any], kind: str, sticker_id: str, now: float) -> float:
    then = group[f"{kind}_at"].get(sticker_id, now)
    return group[kind].get(sticker_id, 0.0) * 2 ** (-max(0.0, now - then) / _HALF_LIFE)


class StickerStore:
    def __init__(self, directory: str | Path) -> None:
        self.root = Path(directory).absolute()
        self.lock = RLock()
        self.version = 0
        self.epoch = 0
        self._items: dict[str, Sticker] = {}
        self._sha: dict[str, str] = {}
        self._fingerprints: dict[str, StickerFingerprint] = {}
        self._blocked: dict[str, dict[str, Any]] = {}
        self._blocked_sha: set[str] = set()
        self._blocked_fp: dict[str, StickerFingerprint] = {}
        self._groups: dict[str, dict[str, Any]] = {}
        self._memory_files: dict[str, bytes] = {}
        self._learning: dict[str, object] = {}
        self._dirty_index = False
        self._dirty_blocked = False
        self._dirty_groups: set[str] = set()
        self._memory_only = False
        self._loaded = False

    def load(self, cfg: StickerConfig) -> None:
        with self.lock:
            if self._loaded:
                return
            self._loaded = True
            index = _read_json(self.root / "index.json", [])
            for raw in index if isinstance(index, list) else ():
                if not isinstance(raw, dict):
                    continue
                try:
                    record = Sticker(**{key: value for key, value in raw.items() if key in _FIELDS})
                    if (not ID_PATTERN.fullmatch(record.id) or record.ext not in MEDIA_TYPES
                            or record.status not in STATUSES or record.id != "s_" + record.sha256[:12]):
                        continue
                except TypeError:
                    continue
                tags = normalize_tags(raw, cfg.blocked_words)
                for key, value in tags.items():
                    setattr(record, key, value)
                if record.status == LEARNING:
                    record.status = PENDING
                    self._dirty_index = True
                self._items[record.id] = record
                self._sha[record.sha256] = record.id
                if fingerprint := _fingerprint(raw):
                    self._fingerprints[record.id] = fingerprint
            blocked = _read_json(self.root / "blocked.json", [])
            for raw in blocked if isinstance(blocked, list) else ():
                if (isinstance(raw, dict) and isinstance(raw.get("id"), str)
                        and ID_PATTERN.fullmatch(raw["id"]) and isinstance(raw.get("sha256"), str)):
                    self._remember_block(raw)
            for record in self._items.values():
                if record.status == BLOCKED and record.id not in self._blocked:
                    self._remember_block(self._block_entry(record, record.unsafe_reason))
                    self._dirty_blocked = True
                elif record.id in self._blocked and record.status != BLOCKED:
                    record.status = BLOCKED
                    record.unsafe_reason = self._blocked[record.id].get("reason", "")
                    self._dirty_index = True
            for path in (self.root / "groups").glob("*.json"):
                group = _read_json(path, {})
                if isinstance(group, dict) and isinstance(group.get("group_id"), str):
                    group_id = group["group_id"]
                    if path.name != _group_file(group_id):
                        continue
                    default = self._group(group_id)
                    for key in ("seen", "seen_at", "sent", "sent_at"):
                        val = group.get(key)
                        if isinstance(val, dict):
                            default[key] = {sid: n for sid, n in val.items() if isinstance(n, (int, float))}
                    if isinstance(group.get("sent_log"), list):
                        default["sent_log"] = sorted(ts for ts in group["sent_log"] if isinstance(ts, (int, float)))
                    default["last_was_sticker"] = group.get("last_was_sticker") is True
            self.version += 1
            self.flush()

    def _write(self, relative: str, data: bytes, *, image: bool = False) -> None:
        if not self._memory_only:
            try:
                _atomic_write(self.root / relative, data)
                return
            except OSError as exc:
                self._memory_only = True
                _LOG.warning("sticker store switched to memory error=%s", type(exc).__name__)
        if image:
            self._memory_files[relative] = data

    def _remove(self, relative: str) -> None:
        self._memory_files.pop(relative, None)
        if not self._memory_only:
            try:
                (self.root / relative).unlink(missing_ok=True)
            except OSError as exc:
                self._memory_only = True
                _LOG.warning("sticker store switched to memory error=%s", type(exc).__name__)

    def _read_image(self, relative: str) -> bytes | None:
        try:
            if relative in self._memory_files:
                return self._memory_files[relative]
            return (self.root / relative).read_bytes()
        except OSError:
            return None

    def flush(self) -> None:
        with self.lock:
            self._flush_structure()
            for group_id in self._dirty_groups:
                self._write(f"groups/{_group_file(group_id)}", _json(self._groups[group_id]))
            self._dirty_groups.clear()

    def _flush_structure(self) -> None:
        # 写入黑名单在前，防止中途退出后漏拦已拉黑的文件。
        if self._dirty_blocked:
            self._write("blocked.json", _json(list(self._blocked.values())))
            self._dirty_blocked = False
        self._flush_index()

    def _flush_index(self) -> None:
        if self._dirty_index:
            self._write("index.json", _json([asdict(record) for record in self._items.values()]))
            self._dirty_index = False

    def _remember_block(self, raw: dict[str, Any]) -> None:
        self._blocked[raw["id"]] = raw
        self._blocked_sha.add(raw["sha256"])
        if fingerprint := _fingerprint(raw):
            self._blocked_fp[raw["id"]] = fingerprint

    @staticmethod
    def _block_entry(record: Sticker, reason: str) -> dict[str, Any]:
        return {
            "id": record.id, "sha256": record.sha256, "phash": record.phash, "dhash": record.dhash,
            "color": record.color, "aspect": record.aspect, "reason": reason, "at": time.time(),
        }

    def exact(self, sticker_id: str, digest: str) -> tuple[str, str] | None:
        with self.lock:
            if sticker_id in self._blocked or digest in self._blocked_sha:
                return "blocked", sticker_id
            if sid := self._sha.get(digest):
                return ("blocked" if self._items[sid].status == BLOCKED else "duplicate"), sid
            # 即使截断哈希碰撞也不覆写已有文件。
            if sticker_id in self._items:
                return "full", sticker_id
            return None

    def similar(self, fingerprint: StickerFingerprint | None, cfg: StickerConfig) -> tuple[str, str] | None:
        with self.lock:
            if not fingerprint:
                return None
            best: tuple[float, ...] | None = None
            for result, cache in (("blocked", self._blocked_fp), ("duplicate", self._fingerprints)):
                for sid, other in cache.items():
                    if result == "duplicate" and self._items[sid].status == BLOCKED:
                        continue
                    distances = (
                        (fingerprint.phash ^ other.phash).bit_count(),
                        (fingerprint.dhash ^ other.dhash).bit_count(),
                        sum(abs(a - b) for a, b in zip(fingerprint.color, other.color, strict=True)) / 48,
                        abs(fingerprint.aspect - other.aspect) / max(fingerprint.aspect, other.aspect),
                    )
                    best = distances if best is None else min(best, distances)
                    if (distances[0] <= cfg.collect_dup_phash and distances[1] <= cfg.collect_dup_dhash
                            and distances[2] <= cfg.collect_dup_color and distances[3] <= cfg.collect_dup_aspect):
                        _LOG.debug("sticker distances best=%s match=%s id=%s", best, result, sid)
                        return result, sid
            _LOG.debug("sticker distances best=%s match=none", best)
            return None

    def add(self, record: Sticker, original: bytes, still: bytes | None, cfg: StickerConfig,
            fingerprint: StickerFingerprint | None) -> bool:
        with self.lock:
            need = len(self._items) - cfg.max_items + 1
            if need > 0:
                candidates = sorted(
                    (old for old in self._items.values() if old.status == READY and not old.pinned),
                    key=lambda old: (old.sent, old.last_sent_at or old.created_at),
                )
                if len(candidates) < need:
                    return False
                for old in candidates[:need]:
                    self._delete(old)
            self._write(f"files/{record.id}.{record.ext}", original, image=True)
            if still is not None:
                self._write(f"files/{record.id}.send.png", still, image=True)
            self._items[record.id] = record
            self._sha[record.sha256] = record.id
            if fingerprint:
                self._fingerprints[record.id] = fingerprint
            self.version += 1
            self._dirty_index = True
            self.flush()
            return True

    def _delete(self, record: Sticker) -> None:
        del self._items[record.id]
        self._sha.pop(record.sha256, None)
        self._fingerprints.pop(record.id, None)
        self._learning.pop(record.id, None)
        self._remove(f"files/{record.id}.{record.ext}")
        self._remove(f"files/{record.id}.send.png")
        for group_id, group in self._groups.items():
            for key in ("seen", "seen_at", "sent", "sent_at"):
                if group[key].pop(record.id, None) is not None:
                    self._dirty_groups.add(group_id)
        self.version += 1
        self._dirty_index = True

    def delete(self, sticker_id: str) -> bool:
        with self.lock:
            if not (record := self._items.get(sticker_id)):
                return False
            self._delete(record)
            self.flush()
            return True

    def block(self, sticker_id: str, reason: str) -> bool:
        with self.lock:
            if not (record := self._items.get(sticker_id)):
                return False
            self._remember_block(self._block_entry(record, reason))
            self._learning.pop(sticker_id, None)
            record.status = BLOCKED
            record.unsafe_reason = reason
            record.error = ""
            self.version += 1
            self._dirty_blocked = self._dirty_index = True
            self._flush_structure()
            return True

    def unblock(self, sticker_id: str) -> bool:
        with self.lock:
            if not (raw := self._blocked.pop(sticker_id, None)):
                return False
            self._blocked_fp.pop(sticker_id, None)
            self._blocked_sha.discard(raw["sha256"])
            if record := self._items.get(sticker_id):
                record.status = PENDING
                record.unsafe_reason = record.error = ""
                self._dirty_index = True
            self.version += 1
            self._dirty_blocked = True
            self._flush_index()
            self._flush_structure()
            return True

    def pending(self) -> list[str]:
        with self.lock:
            return [record.id for record in self._items.values() if record.status == PENDING]

    def ids(self) -> list[str]:
        """库里的全部 id（含各状态）：批量操作要先拿快照再逐条改，不能边遍历边改。"""
        with self.lock:
            return list(self._items)

    def get(self, sticker_id: str) -> Sticker | None:
        with self.lock:
            return copy.deepcopy(self._items.get(sticker_id))

    def ready(self) -> list[Sticker]:
        with self.lock:
            return [copy.deepcopy(record) for record in self._items.values() if record.status == READY]

    def update(self, sticker_id: str, updates: dict[str, Any], *, status: str | None = None) -> bool:
        with self.lock:
            if not (record := self._items.get(sticker_id)):
                return False
            if status is not None:
                self._learning.pop(sticker_id, None)
                record.status = status
            for key, value in updates.items():
                setattr(record, key, value)
            self.version += 1
            self._dirty_index = True
            self._flush_structure()
            return True

    def begin_learning(self, sticker_id: str) -> object | None:
        with self.lock:
            if not (record := self._items.get(sticker_id)) or record.status != PENDING:
                return None
            token = object()
            self._learning[sticker_id] = token
            record.status = LEARNING
            self._dirty_index = True
            return token

    def is_learning(self, sticker_id: str, token: object) -> bool:
        with self.lock:
            return self._learning.get(sticker_id) is token

    def finish_learning(self, sticker_id: str, token: object, status: str, updates: dict[str, Any]) -> bool:
        with self.lock:
            if not self.is_learning(sticker_id, token):
                return False
            if status == BLOCKED:
                return self.block(sticker_id, updates["unsafe_reason"])
            return self.update(sticker_id, updates, status=status)

    def resanitize(self, cfg: StickerConfig) -> None:
        with self.lock:
            for record in self._items.values():
                current = {key: getattr(record, key) for key in normalize_tags({})}
                tags = normalize_tags(current, cfg.blocked_words)
                if tags != current:
                    for key, value in tags.items():
                        setattr(record, key, value)
                    self._dirty_index = True
            self.version += 1
            self._flush_structure()

    def file(self, sticker_id: str, *, still: bool = False) -> tuple[bytes, str] | None:
        with self.lock:
            if not (record := self._items.get(sticker_id)):
                return None
            ext = "send.png" if still else record.ext
            data = self._read_image(f"files/{record.id}.{ext}")
            if data is None:
                return None
            return data, MEDIA_TYPES["png" if still else record.ext]

    def path(self, sticker_id: str, *, still: bool = False) -> str:
        with self.lock:
            if not (record := self._items.get(sticker_id)):
                return ""
            relative = f"files/{record.id}.{'send.png' if still else record.ext}"
            path = self.root / relative
            return str(path) if relative not in self._memory_files and path.is_file() else ""

    def write_still(self, sticker_id: str, data: bytes) -> None:
        with self.lock:
            if sticker_id in self._items:
                self._write(f"files/{sticker_id}.send.png", data, image=True)

    def _group(self, group_id: str) -> dict[str, Any]:
        return self._groups.setdefault(group_id, {
            "group_id": group_id, "seen": {}, "seen_at": {}, "sent": {}, "sent_at": {}, "sent_log": [],
            "last_was_sticker": False,
        })

    def seen(self, group_id: str, sticker_id: str, now: float) -> None:
        with self.lock:
            if group_id and sticker_id in self._items and self._items[sticker_id].status != BLOCKED:
                group = self._group(group_id)
                group["seen"][sticker_id] = _decayed(group, "seen", sticker_id, now) + 1
                group["seen_at"][sticker_id] = now
                self._dirty_groups.add(group_id)

    def offered(self, sticker_ids: tuple[str, ...]) -> None:
        with self.lock:
            for sid in set(sticker_ids):
                if (record := self._items.get(sid)) and record.status == READY:
                    record.offered += 1
                    self._dirty_index = True

    def sent(self, group_id: str, sticker_id: str, now: float) -> None:
        with self.lock:
            group = self._group(group_id)
            if record := self._items.get(sticker_id):
                record.sent += 1
                record.last_sent_at = now
                self._dirty_index = True
                group["sent"][sticker_id] = _decayed(group, "sent", sticker_id, now) + 1
                group["sent_at"][sticker_id] = now
            group["sent_log"] = [ts for ts in group["sent_log"] if ts > now - 3600] + [now]
            group["last_was_sticker"] = True
            self._dirty_groups.add(group_id)

    def replied(self, group_id: str) -> None:
        with self.lock:
            if (group := self._groups.get(group_id)) and group["last_was_sticker"]:
                group["last_was_sticker"] = False
                self._dirty_groups.add(group_id)

    def group_usage(self, group_id: str, now: float) -> tuple[dict[str, float], dict[str, float]]:
        with self.lock:
            if not (group := self._groups.get(group_id)):
                return {}, {}
            return {sid: _decayed(group, "seen", sid, now) for sid in group["seen"]}, dict(group["sent_at"])

    def send_state(self, group_id: str, now: float) -> tuple[int, float | None, bool]:
        with self.lock:
            if not (group := self._groups.get(group_id)):
                return 0, None, False
            times = group["sent_log"]
            return sum(ts > now - 3600 for ts in times), times[-1] if times else None, group["last_was_sticker"]

    def counts(self) -> dict[str, int]:
        with self.lock:
            counts = Counter(record.status for record in self._items.values())
            return {status: counts[status] for status in STATUSES}

    def page(self, *, status: str, q: str, offset: int, limit: int) -> dict[str, Any]:
        with self.lock:
            now = time.time()
            rows = [record for record in self._items.values() if not status or record.status == status]
            if q:
                query = q.casefold()
                rows = [record for record in rows if query in " ".join((
                    record.id, record.meaning, record.text_in_image, record.tone, *record.emotions, *record.scenes,
                )).casefold()]
            rows.sort(key=lambda record: (record.pinned, record.created_at, record.id), reverse=True)
            items = []
            for record in rows[offset:offset + limit]:
                seen = sum(_decayed(group, "seen", record.id, now) for group in self._groups.values())
                items.append(dict(asdict(record), seen=round(seen, 2), acceptance=record.acceptance))
            return {"items": items, "total": len(rows), "offset": offset, "limit": limit}

    def export(self) -> bytes:
        with self.lock:
            output = BytesIO()
            with ZipFile(output, "w") as archive:
                archive.writestr("index.json", _json([asdict(record) for record in self._items.values()]))
                archive.writestr("blocked.json", _json(list(self._blocked.values())))
                for group_id, group in self._groups.items():
                    archive.writestr(f"groups/{_group_file(group_id)}", _json(group))
                for record in self._items.values():
                    for ext in (record.ext, "send.png"):
                        path = f"files/{record.id}.{ext}"
                        if (data := self._read_image(path)) is not None:
                            archive.writestr(path, data)
            return output.getvalue()

    def clear(self) -> int:
        with self.lock:
            count = len(self._items)
            self.epoch += 1
            for record in list(self._items.values()):
                self._delete(record)
            for group_id in self._groups:
                self._remove(f"groups/{_group_file(group_id)}")
            self._groups.clear()
            self._dirty_groups.clear()
            self._blocked.clear()
            self._blocked_sha.clear()
            self._blocked_fp.clear()
            self._dirty_index = self._dirty_blocked = True
            self.version += 1
            self._flush_structure()
            return count
