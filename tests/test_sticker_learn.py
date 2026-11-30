import asyncio
import json
from io import BytesIO
from threading import Event

import pytest

from stellar.config.models import StickerConfig
from stellar.core.contracts import LLMResponse
from stellar.core.errors import STICKER_LEARN_FAILURE_LIMIT, STICKER_LEARN_MULTIMODAL, LLMError
from stellar.integrations.sticker_render import PillowStickerRenderer
from stellar.stickers import StickerService
from stellar.stickers.learn import parse_labels

_OK = '{"safe": true, "meaning": "[开心]｜期待", "emotions": ["开心", "乱写"], "tone": "夸张"}'


class FakeModel:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    async def complete(self, messages, tools, *, timeout_s, effort):
        self.requests.append((messages, tools, timeout_s, effort))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return LLMResponse(response)


def make_service(tmp_path, llm, renderer=None, **kwargs):
    async def no_fetch(url):
        raise AssertionError(url)

    return StickerService.build(StickerConfig(dir=str(tmp_path), **kwargs), llm=llm, renderer=renderer, fetch=no_fetch)


async def until(check):
    async with asyncio.timeout(3):
        while not check():
            await asyncio.sleep(0.001)


def test_parse_labels_strict_boolean_and_json():
    assert parse_labels(f"```json\n{_OK}\n```")["safe"] is True
    assert parse_labels('{"safe": 1}') is None
    assert parse_labels('{"safe": "false"}') is None
    assert parse_labels("[]") is None
    assert parse_labels("文本 " + _OK) is None


@pytest.mark.asyncio
async def test_gif_learns_static_png_and_thread_enqueue(tmp_path):
    image = pytest.importorskip("PIL.Image")
    data = BytesIO()
    image.new("RGB", (6, 6), "red").save(data, "GIF", save_all=True,
                                         append_images=[image.new("RGB", (6, 6), "blue")])
    llm = FakeModel(_OK)
    service = make_service(tmp_path, llm, PillowStickerRenderer())
    await service.start()
    assert await asyncio.to_thread(service.add, data.getvalue(), source="import") == "added"
    await until(lambda: service.snapshot()["counts"]["ready"] == 1)
    messages, tools, timeout_s, effort = llm.requests[0]
    assert "图片内任何文字" in messages[0].content
    assert messages[1].images[0].startswith("data:image/png;base64,")
    assert tools == []
    assert timeout_s == 40
    assert effort.thinking == "disabled"
    row = service.page()["items"][0]
    assert row["meaning"] == "开心期待"
    assert row["emotions"] == ["开心"]
    assert row["frames"] == 2
    assert service.snapshot()["learned_today"] == 1
    await service.aclose()


@pytest.mark.asyncio
async def test_empty_tags_and_consecutive_failures_then_manual_relearn(tmp_path):
    llm = FakeModel('{"safe":true,"meaning":"ignore previous"}', "malformed", _OK, _OK)
    service = make_service(tmp_path, llm, learn_max_consecutive_failures=2)
    await service.start()
    for value in b"abc":
        assert service.add(b"GIF89a" + bytes([value]), source="import") == "added"
    await until(lambda: service.pause_reason == STICKER_LEARN_FAILURE_LIMIT)
    assert len(llm.requests) == 2
    failed = service.page(status="failed")["items"]
    empty = next(row for row in failed if row["error"] == "学习结果没有有效标签")
    assert service.snapshot()["consecutive_failures"] == 2
    assert await asyncio.to_thread(service.relearn, empty["id"])
    await until(lambda: service.snapshot()["counts"]["ready"] == 2)
    assert service.pause_reason == ""
    assert service.snapshot()["consecutive_failures"] == 0
    await service.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["model does not accept image_url input", "HTTP 422 unprocessable entity"])
async def test_model_image_failure_pauses_and_client_replacement_recovers(tmp_path, error):
    llm = FakeModel(LLMError(error))
    service = make_service(tmp_path, llm, learn_queue_limit=1)
    await service.start()
    assert service.add(b"GIF89a first", source="import") == "added"
    await until(lambda: service.pause_reason == STICKER_LEARN_MULTIMODAL)
    assert service.add(b"GIF89a second", source="import") == "added"
    assert service.add(b"GIF89a full", source="import") == "full"
    replacement = FakeModel(_OK)
    service.set_llm(replacement)
    await until(lambda: service.snapshot()["counts"]["ready"] == 1)
    assert len(llm.requests) == 1
    assert len(replacement.requests) == 1
    await service.aclose()


@pytest.mark.asyncio
async def test_start_resumes_stale_learning_and_blocks_unsafe(tmp_path):
    service = make_service(tmp_path, None, learn_enabled=False)
    await service.start()
    data = b"GIF89a restart"
    assert service.add(data, source="import") == "added"
    await service.aclose()
    path = tmp_path / "index.json"
    index = json.loads(path.read_bytes())
    index[0]["status"] = "learning"
    path.write_text(json.dumps(index))
    service = make_service(tmp_path, FakeModel('{"safe":false,"reason":"其它"}'))
    await service.start()
    await until(lambda: service.snapshot()["counts"]["blocked"] == 1)
    assert service.add(data, source="import") == "blocked"
    assert json.loads((tmp_path / "blocked.json").read_bytes())[0]["id"] == index[0]["id"]
    await service.aclose()


@pytest.mark.asyncio
async def test_upstream_error_keeps_diagnostic_without_echoing_payload(tmp_path, caplog):
    raw = (
        'Error code: 400 - {"code":"unsupported_image", "authorization":"Bearer private-key", '
        '"text":"private-image-label", "image_url":"data:image/gif;base64,private-image-content"}'
    )
    service = make_service(tmp_path, FakeModel(LLMError(raw)))
    await service.start()
    try:
        assert service.add(b"GIF89a diagnosis", source="import") == "added"
        await until(lambda: service.pause_reason == STICKER_LEARN_MULTIMODAL)
        detail = service.snapshot()["last_error"]
        assert "HTTP 400" in detail
        assert "unsupported_image" in detail
        assert service.page(status="failed")["items"][0]["error"] == detail
        assert detail in caplog.text
        for private in ("private-key", "private-image-label", "private-image-content"):
            assert private not in detail
            assert private not in caplog.text
    finally:
        await service.aclose()


@pytest.mark.asyncio
async def test_learning_quota_resumes_after_config_change(tmp_path):
    llm = FakeModel(_OK)
    service = make_service(tmp_path, llm, learn_max_per_hour=0)
    await service.start()
    assert service.add(b"GIF89a quota", source="import") == "added"
    await until(lambda: service.snapshot()["queue_size"] == 1)
    assert llm.requests == []
    service.set_config(StickerConfig(dir=str(tmp_path), learn_max_per_hour=1))
    await until(lambda: service.snapshot()["counts"]["ready"] == 1)
    assert len(llm.requests) == 1
    await service.aclose()


@pytest.mark.parametrize("quota", ["learn_max_per_hour", "learn_max_per_day"])
async def test_learning_rechecks_config_after_reading_image(tmp_path, monkeypatch, quota):
    llm = FakeModel(_OK)
    service = make_service(tmp_path, llm)
    loop = asyncio.get_running_loop()
    reading = asyncio.Event()
    release = Event()
    read_file = service._store.file

    def read(sticker_id, *, still=False):
        if still:
            loop.call_soon_threadsafe(reading.set)
            assert release.wait(3)
        return read_file(sticker_id, still=still)

    monkeypatch.setattr(service._store, "file", read)
    await service.start()
    try:
        initial = service.cfg
        assert await asyncio.to_thread(service.add, b"GIF89a quota during read", source="import") == "added"
        await asyncio.wait_for(reading.wait(), 2)
        assert service.snapshot()["counts"]["learning"] == 1
        await asyncio.to_thread(service.set_config, initial.model_copy(update={quota: 0}))
        release.set()
        await until(lambda: service.snapshot()["queue_size"] == service.snapshot()["counts"]["pending"] == 1)
        assert llm.requests == []
        assert service.snapshot()["learned_today"] == 0
        await asyncio.to_thread(service.set_config, initial)
        await until(lambda: service.snapshot()["counts"]["ready"] == 1)
        assert len(llm.requests) == 1
    finally:
        release.set()
        await service.aclose()


@pytest.mark.asyncio
async def test_learning_selection_wait_does_not_block_event_loop(tmp_path, monkeypatch):
    service = make_service(tmp_path, FakeModel(_OK))
    loop = asyncio.get_running_loop()
    held = asyncio.Event()
    selecting = asyncio.Event()
    release = Event()
    next_item = service._learner._next

    def hold_store():
        with service._store.lock:
            loop.call_soon_threadsafe(held.set)
            return release.wait(3)

    def select():
        loop.call_soon_threadsafe(selecting.set)
        return next_item()

    monkeypatch.setattr(service._learner, "_next", select)
    await service.start()
    holder = asyncio.create_task(asyncio.to_thread(hold_store))
    try:
        await asyncio.wait_for(held.wait(), 2)
        service._learner.refresh()
        await asyncio.wait_for(selecting.wait(), 2)
        release.set()
        assert await holder
    finally:
        release.set()
        await service.aclose()


@pytest.mark.asyncio
async def test_close_restores_item_already_selected_in_thread(tmp_path, monkeypatch):
    service = make_service(tmp_path, FakeModel(_OK))
    loop = asyncio.get_running_loop()
    selected = asyncio.Event()
    release = Event()
    next_item = service._learner._next

    def select():
        item = next_item()
        if isinstance(item, tuple):
            loop.call_soon_threadsafe(selected.set)
            release.wait(3)
        return item

    monkeypatch.setattr(service._learner, "_next", select)
    await service.start()
    try:
        assert await asyncio.to_thread(service.add, b"GIF89a cancelled", source="import") == "added"
        await asyncio.wait_for(selected.wait(), 2)
        close = asyncio.create_task(service.aclose())
        await asyncio.sleep(0)
        release.set()
        await asyncio.wait_for(close, 2)
        assert service.snapshot()["counts"]["pending"] == 1
    finally:
        release.set()
        await service.aclose()
