"""按群排序、缓存并解析可发送的表情候选。"""

from __future__ import annotations

import math
import time
from collections.abc import Sequence

from stellar.config.models import StickerConfig
from stellar.core.logging import get_logger

from .model import ID_PATTERN, READY, Sticker, normalize_tags
from .store import StickerStore

_MENU_LIMIT = 1600
def _head(allow_only: bool) -> str:
    rules = [
        "1. 想发就发，不想发就不发；不要为了热闹硬发。",
        "2. 要发时在回复最后单独一行写 [[表情: s_xxx]]，最多一个。",
    ]
    if allow_only:
        rules.append(f"{len(rules) + 1}. 只想发表情、不想说话时，整条回复只写这一行。")
    rules.append(f"{len(rules) + 1}. 被问到具体问题（数据、材料、攻略）时，表情只能跟在回答后面，不能代替回答。")
    rules.append(f"{len(rules) + 1}. 不要描述这张表情，也不要说「给你发个表情」。")
    return "# 表情包（可选）\n" + "\n".join(rules) + "\n可用："


def render_menu(stickers: Sequence[Sticker], *, common: frozenset[str] = frozenset(),
                allow_only: bool = True, max_chars: int = _MENU_LIMIT,
                blocked_words: Sequence[str] = ()) -> tuple[str, tuple[str, ...]] | None:
    text = _head(allow_only)
    ids = []
    for sticker in stickers:
        if not ID_PATTERN.fullmatch(sticker.id):
            continue
        tags = normalize_tags({"meaning": sticker.meaning, "emotions": sticker.emotions, "scenes": sticker.scenes},
                              blocked_words)
        labels = "、".join(dict.fromkeys(tags["emotions"] + tags["scenes"]))
        parts = (sticker.id, tags["meaning"], labels, "·本群常用" if sticker.id in common else "")
        if not any(parts[1:3]):
            continue
        row = "\n" + "｜".join(part for part in parts if part)
        if len(text) + len(row) > max_chars:
            continue
        text += row
        ids.append(sticker.id)
    return (text, tuple(ids)) if ids else None


def _cooling(sid: str, last_sent: dict[str, float], now: float, cfg: StickerConfig) -> bool:
    return sid in last_sent and now - last_sent[sid] < cfg.send_same_cooldown_s


def _affinity(seen: float) -> float:
    return min(1.0, math.log1p(seen) / math.log1p(20))


class StickerPicker:
    def __init__(self, store: StickerStore) -> None:
        self._store = store
        self._cache: dict[str, tuple[tuple[str, tuple[str, ...]] | None, float, int]] = {}

    def block(self, group_id: str, cfg: StickerConfig) -> tuple[str, tuple[str, ...]] | None:
        with self._store.lock:
            now = time.time()
            count, _, _ = self._store.send_state(group_id, now)
            if not cfg.enabled or not cfg.send_enabled or count >= cfg.send_max_per_group_hour:
                return None
            version = self._store.version
            if (cached := self._cache.get(group_id)) and now < cached[1] and version == cached[2]:
                return cached[0]
            seen, last_sent = self._store.group_usage(group_id, now)
            ready = self._store.ready()
            popular = sorted((record.id for record in ready if seen.get(record.id, 0) > 0),
                             key=lambda sid: (-seen[sid], sid))
            common = frozenset(popular[:math.ceil(len(ready) / 5)])

            def score(record: Sticker) -> float:
                return (2.2 * _affinity(seen.get(record.id, 0)) + record.acceptance
                        + 1.6 * (record.id not in last_sent) - 3.0 * _cooling(record.id, last_sent, now, cfg))

            ranked = sorted((record for record in ready if not _cooling(record.id, last_sent, now, cfg)),
                            key=lambda record: (-score(record), record.id))
            limit = cfg.send_inject_top_k
            pins = [record for record in ranked if record.pinned][:min(cfg.send_pin_slots, limit)]
            rest = [record for record in ranked if record not in pins]
            explore = [record for record in rest if record.id not in last_sent][:min(2, limit - len(pins))]
            regular = [record for record in rest if record not in explore][:limit - len(pins) - len(explore)]
            selected = pins + regular + explore
            menu = render_menu(selected, common=common, allow_only=cfg.send_allow_sticker_only,
                               blocked_words=cfg.blocked_words)
            self._cache[group_id] = menu, now + cfg.send_inject_ttl_s, version
            return menu

    def resolve(self, token: str, group_id: str, cfg: StickerConfig) -> Sticker | None:
        if not (token := token.strip()) or not cfg.enabled or not cfg.send_enabled:
            return None
        with self._store.lock:
            now = time.time()
            seen, last_sent = self._store.group_usage(group_id, now)
            if token.startswith("s_"):
                record = self._store.get(token)
                if record and record.status == READY and not _cooling(token, last_sent, now, cfg):
                    return record
                get_logger(group_id, stage="sticker.pick").debug("sticker miss reason=id")
                return None

            def match(record: Sticker) -> tuple[float, float]:
                if token in record.emotions or token in record.scenes:
                    base = 1.0
                elif token.casefold() in record.meaning.casefold():
                    base = 0.5
                else:
                    base = 0.0
                return base, _affinity(seen.get(record.id, 0))

            best = max((row for row in self._store.ready() if not _cooling(row.id, last_sent, now, cfg)),
                       key=match, default=None)
            if best and match(best)[0] >= 0.5:
                return best
            get_logger(group_id, stage="sticker.pick").debug("sticker miss reason=intent")
            return None

    def allow(self, group_id: str, cfg: StickerConfig) -> bool:
        now = time.time()
        count, latest, consecutive = self._store.send_state(group_id, now)
        return (cfg.enabled and cfg.send_enabled and count < cfg.send_max_per_group_hour and not consecutive
                and (latest is None or now - latest >= cfg.send_min_gap_s))

    def mark_sent(self, group_id: str, sticker: Sticker) -> None:
        with self._store.lock:
            self._store.sent(group_id, sticker.id, time.time())
            self._cache.pop(group_id, None)
