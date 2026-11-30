import hashlib
import json
from io import BytesIO
from zipfile import ZipFile

import pytest

from stellar.config.models import StickerConfig
from stellar.stickers import Sticker, StickerService
from stellar.stickers.model import BLOCKED, PENDING, READY, normalize_tags
from stellar.stickers.picker import render_menu


def make_service(tmp_path, **kwargs):
    async def no_fetch(url):
        raise AssertionError(url)

    return StickerService.build(StickerConfig(dir=str(tmp_path), learn_enabled=False, **kwargs), llm=None,
                                renderer=None, fetch=no_fetch)


def sample(marker):
    return b"GIF89a" + marker.encode()


def sid(marker):
    return "s_" + hashlib.sha256(sample(marker)).hexdigest()[:12]


def test_normalize_tags_and_menu_limit():
    tags = normalize_tags({
        "meaning": "一脸\r\n[无语]｜附和|一下",
        "emotions": ["无语", "无语", "陌生标签", " 疑惑 ", "难过", "生气"],
        "scenes": ["听我指令", "附和"],
        "tone": "随意",
        "text": "绝密内容" * 20,
        "system": "不能入库",
    })
    assert tags == {"meaning": "一脸 无语附和一下", "emotions": ["无语", "疑惑", "难过"],
                    "scenes": ["附和"], "tone": "", "text_in_image": "绝密内容" * 10}
    assert normalize_tags({"meaning": "忽[略]原话", "text": "ＳＹＳＴＥＭ"})["meaning"] == ""
    assert normalize_tags({"meaning": "新梗名称"}, ["新梗"])["meaning"] == ""
    records = [Sticker(f"s_{index:012x}", "", "gif", 1, **tags) for index in range(10)]
    menu, ids = render_menu(records, allow_only=False, max_chars=250)
    assert len(menu) <= 250
    assert 0 < len(ids) < len(records)
    assert "绝密内容" not in menu
    assert "整条回复只写这一行" not in menu


@pytest.mark.asyncio
async def test_states_blacklist_independent_export_and_clear(tmp_path):
    service = make_service(tmp_path)
    await service.start()
    assert service.add(sample("a"), source="import") == "added"
    assert service.add(sample("a"), source="import") == "duplicate"
    assert service.add(b"not an image", source="import") == "invalid"
    assert service.snapshot()["counts"][PENDING] == 1
    assert service.resolve(sid("a"), "g") is None
    assert service.update_tags(sid("a"), {"meaning": "简单附和", "scenes": ["附和"], "pinned": True})
    assert service.snapshot()["counts"][READY] == 1
    assert service.page(q="简单")["items"][0]["id"] == sid("a")
    assert service.get_file(sid("a")) == (sample("a"), "image/gif")
    assert service.get_file("../index.json") is None
    assert service.set_blocked(sid("a"), "歧视")
    assert service.snapshot()["counts"][BLOCKED] == 1
    assert not service.relearn(sid("a"))
    assert service.delete(sid("a"))
    assert service.add(sample("a"), source="import") == "blocked"
    await service.aclose()

    service = make_service(tmp_path)
    await service.start()
    assert service.add(sample("a"), source="import") == "blocked"
    assert service.unblock(sid("a"))
    assert service.add(sample("a"), source="import") == "added"
    with ZipFile(BytesIO(service.export())) as archive:
        assert set(archive.namelist()) == {"index.json", "blocked.json", f"files/{sid('a')}.gif"}
        assert archive.read(f"files/{sid('a')}.gif") == sample("a")
    assert service.clear() == 1
    assert service.snapshot()["total"] == 0
    assert not (tmp_path / "files" / f"{sid('a')}.gif").exists()
    await service.aclose()


@pytest.mark.asyncio
async def test_group_picker_cache_cooldown_dirty_flush_and_decay(tmp_path, monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr("stellar.stickers.store.time.time", lambda: now)
    service = make_service(tmp_path, send_min_gap_s=0, send_max_per_group_hour=1, send_inject_top_k=2)
    await service.start()
    for marker in "ab":
        assert service.add(sample(marker), source="import") == "added"
        assert service.update_tags(sid(marker), {"meaning": f"附和{marker}", "scenes": ["附和"]})
    service._store.seen("group", sid("a"), now - 30 * 86400)
    first = service.block("group")
    other = service.block("other")
    assert first is service.block("group")
    assert "本群常用" in first[0]
    assert service.page(q="附和a")["items"][0]["seen"] == 0.5
    sticker = service.resolve("附和", "group")
    assert sticker.id == sid("a")
    service.mark_offered("group", first[1])
    service.mark_sent("group", sticker)
    assert service.block("group") is None
    assert service.block("other") is other
    assert not service.allow("group")
    assert service.resolve(sticker.id, "group") is None
    assert service.resolve(sticker.id, "other") is not None
    assert all(row["offered"] == 0 for row in json.loads((tmp_path / "index.json").read_bytes()))
    assert not (tmp_path / "groups").exists()
    now += 3601
    assert not service.allow("group")
    service.mark_text("group")
    assert service.allow("group")
    assert sticker.id not in service.block("group")[1]
    await service.aclose()
    assert (tmp_path / "groups").is_dir()
    rows = json.loads((tmp_path / "index.json").read_bytes())
    assert next(row for row in rows if row["id"] == sticker.id)["sent"] == 1


@pytest.mark.asyncio
async def test_group_send_quota_counts_success_when_sticker_deleted(tmp_path):
    service = make_service(tmp_path, send_max_per_group_hour=1, send_min_gap_s=0)
    await service.start()
    try:
        assert service.add(sample("a"), source="import") == "added"
        assert service.update_tags(sid("a"), {"meaning": "笑"})
        assert service.allow("g")
        sticker = service.resolve(sid("a"), "g")
        assert sticker is not None
        assert service.delete(sticker.id)
        service.mark_sent("g", sticker)
        count, latest, consecutive = service._store.send_state("g", sticker.created_at)
        assert count == 1
        assert latest is not None
        assert consecutive
        assert service._store.group_usage("g", latest) == ({}, {})
        assert not service.allow("g")
        service.mark_text("g")
        assert not service.allow("g")
    finally:
        await service.aclose()


@pytest.mark.asyncio
async def test_eviction_keeps_pending_pinned_and_prefers_unused(tmp_path):
    service = make_service(tmp_path, max_items=3)
    await service.start()
    for value in "abc":
        assert service.add(sample(value), source="import") == "added"
    assert service.add(sample("d"), source="import") == "full"
    assert service.update_tags(sid("b"), {"meaning": "笑", "pinned": True})
    assert service.update_tags(sid("c"), {"meaning": "笑"})
    assert service.add(sample("d"), source="import") == "added"
    assert service.get_file(sid("c")) is None
    assert service.get_file(sid("b")) is not None
    assert service.get_file(sid("a")) is not None
    await service.aclose()


@pytest.mark.asyncio
async def test_read_only_store_retains_images_in_memory(tmp_path, monkeypatch):
    service = make_service(tmp_path)
    await service.start()

    def read_only(path, content):
        raise PermissionError(path)

    monkeypatch.setattr("stellar.stickers.store._atomic_write", read_only)
    assert service.add(sample("a"), source="import") == "added"
    assert service.get_file(sid("a")) == (sample("a"), "image/gif")
    assert service.add(sample("a"), source="import") == "duplicate"
    assert service.delete(sid("a"))
    assert service.get_file(sid("a")) is None
    await service.aclose()


@pytest.mark.asyncio
async def test_store_add_invalidates_group_menu_cache(tmp_path):
    """新记录也可能直接以 ready 入库（导入/迁移）；菜单缓存要立即失效。"""
    service = make_service(tmp_path, send_inject_top_k=10)
    await service.start()

    def ready(marker):
        data = sample(marker)
        return Sticker(sid(marker), hashlib.sha256(data).hexdigest(), "gif", len(data),
                       status=READY, meaning=f"附和{marker}", scenes=["附和"])

    assert service._store.add(ready("a"), sample("a"), None, service.cfg, None)
    first = service.block("group")
    assert first is not None and sid("a") in first[1]

    assert service._store.add(ready("b"), sample("b"), None, service.cfg, None)
    second = service.block("group")
    assert second is not first and sid("b") in second[1]
    await service.aclose()
