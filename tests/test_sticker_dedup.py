from io import BytesIO

import pytest

from stellar.config.models import StickerConfig
from stellar.integrations import sticker_render
from stellar.stickers import StickerService

Image = pytest.importorskip("PIL.Image")
ImageDraw = pytest.importorskip("PIL.ImageDraw")


def encode(image, fmt="PNG", **options):
    out = BytesIO()
    image.save(out, format=fmt, **options)
    return out.getvalue()


def image(*, color="orange", invert=False, triangle=False):
    canvas = Image.new("RGB", (240, 240), "white")
    draw = ImageDraw.Draw(canvas)
    if triangle:
        draw.regular_polygon((120, 120, 105), 3, fill=color, rotation=90)
    else:
        draw.ellipse((20, 20, 220, 220), fill=color)
    draw.ellipse((63, 63, 80, 85), fill="black")
    draw.ellipse((150, 63, 170, 85), fill="black")
    draw.arc((65, 73 if invert else 115, 175, 150 if invert else 195), 0 if invert else 180,
             180 if invert else 360, fill="black", width=7)
    draw.line((48, 135, 25, 120), fill="black", width=3)
    return canvas


def make_service(tmp_path):
    async def no_fetch(url):
        raise AssertionError(url)

    return StickerService.build(StickerConfig(dir=str(tmp_path), learn_enabled=False, send_still=True), llm=None,
                                renderer=sticker_render.PillowStickerRenderer(), fetch=no_fetch)


@pytest.mark.asyncio
async def test_fingerprint_resizing_compression_and_blacklist(tmp_path):
    service = make_service(tmp_path)
    await service.start()
    original = image()
    assert service.add(encode(original), source="import") == "added"
    assert service.add(encode(original.resize((40, 40), Image.Resampling.LANCZOS)), source="import") == "duplicate"
    assert service.add(encode(original.resize((120, 120), Image.Resampling.LANCZOS)), source="import") == "duplicate"
    assert service.add(encode(original, "JPEG", quality=35), source="import") == "duplicate"
    sid = service.page()["items"][0]["id"]
    assert service.set_blocked(sid, "其它")
    assert service.delete(sid)
    await service.aclose()

    service = make_service(tmp_path)
    await service.start()
    assert service.add(encode(original, "JPEG", quality=35), source="import") == "blocked"
    assert service.add(encode(image(color="blue")), source="import") == "added"
    assert service.add(encode(image(triangle=True)), source="import") == "added"
    assert service.add(encode(image(invert=True)), source="import") == "added"
    await service.aclose()


def test_first_frame_and_bounded_png():
    mark = image()
    gif = encode(mark, "GIF", save_all=True, append_images=[image(color="blue")])
    sig = sticker_render.fingerprint(gif)
    assert sig.frames == 2
    assert sig.phash == sticker_render.fingerprint(encode(mark)).phash
    with Image.open(BytesIO(sticker_render.still_png(gif, max_side=90))) as still:
        assert still.mode == "RGBA"
        assert still.size == (90, 90)
        assert still.n_frames == 1
    assert sticker_render.still_png(b"GIF89a bad") is None


@pytest.mark.asyncio
async def test_decode_failure_exact_hash_fallback_and_lazy_send(tmp_path, monkeypatch):
    service = make_service(tmp_path)
    await service.start()
    assert service.add(b"GIF89a bad", source="import") == "added"
    assert service.add(b"GIF89a bad", source="import") == "duplicate"
    assert service.page()["items"][0]["phash"] == ""
    data = encode(image(), "GIF")
    with monkeypatch.context() as patch:
        patch.setattr(sticker_render, "Image", None)
        assert service.add(data, source="import") == "added"
        row = service.page()["items"][0]
        assert service.update_tags(row["id"], {"meaning": "笑"})
        sticker = service.resolve(row["id"], "group")
        assert service.send_path(sticker).endswith(".gif")
    assert service.send_path(sticker).endswith(".send.png")
    await service.aclose()


@pytest.mark.asyncio
async def test_gif_sent_as_original_by_default(tmp_path):
    async def no_fetch(url):
        raise AssertionError(url)

    service = StickerService.build(StickerConfig(dir=str(tmp_path), learn_enabled=False), llm=None,
                                   renderer=sticker_render.PillowStickerRenderer(), fetch=no_fetch)
    await service.start()
    data = encode(image(), "GIF")
    assert service.add(data, source="import") == "added"
    row = service.page()["items"][0]
    assert service.update_tags(row["id"], {"meaning": "笑"})
    sticker = service.resolve(row["id"], "group")
    assert service.send_path(sticker).endswith(".gif")
    await service.aclose()
