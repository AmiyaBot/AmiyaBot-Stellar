import asyncio

import pytest

from stellar.config.models import StickerConfig
from stellar.core.contracts import FaceEmoji, RequestContext
from stellar.stickers import StickerService


def context(group="g", *urls, faces=None, name="惊讶"):
    faces = faces if faces is not None else [FaceEmoji(name, 6, "") for _ in urls]
    return RequestContext("", "private-user", channel_id=group, image_urls=list(urls), faces=faces)


async def drain(service):
    await asyncio.gather(*service._collector._tasks)


@pytest.mark.asyncio
async def test_only_type_six_face_images_are_collected(tmp_path):
    urls = []

    async def fetch(url):
        urls.append(url)
        return b"GIF89a " + url.encode(), "image/gif"

    cfg = StickerConfig(dir=str(tmp_path), learn_enabled=False)
    service = StickerService.build(cfg, llm=None, renderer=None, fetch=fetch)
    await service.start()
    service.observe(RequestContext("", "private-user", channel_id="g", image_urls=["plain"]))
    service.observe(RequestContext(
        "", "private-user", channel_id="g", image_urls=["type4"], faces=[FaceEmoji("惊讶", 4, "")],
    ))
    service.observe(context("g", "six"))
    await drain(service)
    assert urls == ["six"]
    row = service.page()["items"][0]
    assert row["status"] == "ready"
    assert row["meaning"] == "惊讶"
    await service.aclose()


@pytest.mark.asyncio
async def test_ambiguous_face_and_image_counts_are_skipped(tmp_path):
    urls = []

    async def fetch(url):
        urls.append(url)
        return b"GIF89a " + url.encode(), "image/gif"

    cfg = StickerConfig(dir=str(tmp_path), learn_enabled=False)
    service = StickerService.build(cfg, llm=None, renderer=None, fetch=fetch)
    await service.start()
    service.observe(context("g", "one", "two", faces=[FaceEmoji("惊讶", 6, "")]))
    service.observe(context("g", "three", faces=[FaceEmoji("惊讶", 6, ""), FaceEmoji("无语", 6, "")]))
    await drain(service)
    assert urls == []
    assert service.snapshot()["total"] == 0
    await service.aclose()


@pytest.mark.asyncio
async def test_face_collection_can_be_disabled(tmp_path):
    urls = []

    async def fetch(url):
        urls.append(url)
        return b"GIF89a face", "image/gif"

    cfg = StickerConfig(dir=str(tmp_path), learn_enabled=False, collect_faces=False)
    service = StickerService.build(cfg, llm=None, renderer=None, fetch=fetch)
    await service.start()
    service.observe(context("g", "sticker"))
    await drain(service)
    assert urls == []
    await service.aclose()


@pytest.mark.asyncio
async def test_download_short_circuit_and_seen(tmp_path):
    urls = []

    async def fetch(url):
        urls.append(url)
        return b"GIF89a demo", "image/gif"

    cfg = StickerConfig(dir=str(tmp_path), learn_enabled=False, collect_max_per_group_hour=1,
                        collect_affinity_max=2, collect_exclude_groups=["ignored"])
    service = StickerService.build(cfg, llm=None, renderer=None, fetch=fetch)
    await service.start()
    service.observe(context("ignored", "ignore"))
    service.observe(context("g", "first", "same", "too-many"))
    assert urls == []
    await drain(service)
    assert urls == ["first", "same"]
    row = service.page()["items"][0]
    assert row["seen"] == 2
    assert row["origin_group"] == "g"
    assert "private-user" not in str(row)
    assert service.set_blocked(row["id"], "其它")
    service.observe(context("different", "blocked"))
    await drain(service)
    assert service.page()["items"][0]["seen"] == 2
    await service.aclose()


@pytest.mark.asyncio
async def test_global_quota_short_circuits_without_affinity(tmp_path):
    urls = []

    async def fetch(url):
        urls.append(url)
        return b"GIF89a demo", "image/gif"

    cfg = StickerConfig(dir=str(tmp_path), learn_enabled=False, collect_max_per_day=1, collect_affinity=False)
    service = StickerService.build(cfg, llm=None, renderer=None, fetch=fetch)
    await service.start()
    service.observe(context("g", "first"))
    await drain(service)
    service.observe(context("other", "too-many"))
    await drain(service)
    assert urls == ["first"]
    await service.aclose()


@pytest.mark.asyncio
async def test_collect_same_group_serial_cross_group_concurrent(tmp_path):
    first_two = asyncio.Event()
    release = asyncio.Event()
    active = []

    async def fetch(url):
        active.append(url)
        if len(active) >= 2:
            first_two.set()
        await release.wait()
        return b"GIF89a " + url.encode(), "image/gif"

    cfg = StickerConfig(dir=str(tmp_path), learn_enabled=False, collect_concurrency=2)
    service = StickerService.build(cfg, llm=None, renderer=None, fetch=fetch)
    await service.start()
    service.observe(context("g", "first"))
    service.observe(context("g", "third"))
    service.observe(context("other", "second"))
    await asyncio.wait_for(first_two.wait(), 2)
    assert set(active) == {"first", "second"}
    release.set()
    await drain(service)
    assert active[-1] == "third"
    assert service.snapshot()["total"] == 3
    await service.aclose()


@pytest.mark.parametrize("change", [{"collect_affinity": False}, {"collect_affinity_max": 0}])
async def test_hot_reload_affinity_while_download_is_in_flight(tmp_path, change):
    downloading = asyncio.Event()
    release = asyncio.Event()
    data = b"GIF89a duplicate"

    async def fetch(url):
        downloading.set()
        await release.wait()
        return data, "image/gif"

    cfg = StickerConfig(dir=str(tmp_path), learn_enabled=False)
    service = StickerService.build(cfg, llm=None, renderer=None, fetch=fetch)
    await service.start()
    try:
        assert service.add(data, source="import") == "added"
        service.observe(context("g", "duplicate"))
        await asyncio.wait_for(downloading.wait(), 2)
        service.set_config(cfg.model_copy(update=change))
        release.set()
        await drain(service)
        assert service.page()["items"][0]["seen"] == 0
    finally:
        await service.aclose()


@pytest.mark.parametrize("change", [
    {"collect_enabled": False}, {"collect_faces": False}, {"collect_exclude_groups": ["g"]},
    {"collect_max_per_group_hour": 0}, {"collect_max_per_day": 0},
])
async def test_hot_reload_collection_while_rendering(tmp_path, change):
    from threading import Event

    rendering = asyncio.Event()
    release = Event()
    loop = asyncio.get_running_loop()

    class Renderer:
        def fingerprint(self, data):
            return None

        def still_png(self, data, *, max_side=480):
            loop.call_soon_threadsafe(rendering.set)
            assert release.wait(3)
            return None

    async def fetch(url):
        return b"GIF89a new", "image/gif"

    cfg = StickerConfig(dir=str(tmp_path), learn_enabled=False)
    service = StickerService.build(cfg, llm=None, renderer=Renderer(), fetch=fetch)
    await service.start()
    try:
        service.observe(context("g", "new"))
        await asyncio.wait_for(rendering.wait(), 2)
        service.set_config(cfg.model_copy(update=change))
        release.set()
        await drain(service)
        assert service.snapshot()["total"] == 0
    finally:
        release.set()
        await service.aclose()


def test_face_marker_decodes_name():
    from types import SimpleNamespace

    from stellar.conversation.payload import extract_faces

    data = SimpleNamespace(
        text='前面<faceType=6,faceId="",ext="eyJ0ZXh0IjoiW+aDiuiutl0ifQ==">后面',
        message={},
    )
    assert extract_faces(data) == [FaceEmoji("惊讶", 6, "")]
    assert extract_faces(SimpleNamespace(text='<faceType=6,faceId="",ext="不是base64">', message={})) == []
    assert extract_faces(SimpleNamespace(text="<faceType=6,faceId=\"\",ext=\"\">", message={})) == []
