"""Pillow 表情首帧与感知指纹适配。"""

from __future__ import annotations

from collections.abc import Iterable
from io import BytesIO
from math import cos, pi, sqrt
from statistics import median

from stellar.core.contracts import StickerFingerprint

try:
    from PIL import Image
except ImportError:
    Image = None

_DCT = tuple(tuple(cos((i + 0.5) * k * pi / 32) * (1 if k else 1 / sqrt(2)) for i in range(32))
             for k in range(16))
_MAX_STILL_BYTES = 1024 * 1024
_MAX_PIXELS = 16_000_000


def _open(data: bytes) -> Image.Image:
    image = Image.open(BytesIO(data))
    if image.width * image.height > _MAX_PIXELS:
        image.close()
        raise ValueError("sticker canvas exceeds pixel limit")
    return image


def _bits(values: Iterable[bool]) -> int:
    result = 0
    for value in values:
        result = (result << 1) | value
    return result


def _phash(pixels: list[int]) -> int:
    horizontal = [
        [sum(weight * pixel for weight, pixel in zip(row, pixels[y:y + 32], strict=True)) for row in _DCT]
        for y in range(0, 32 * 32, 32)
    ]
    low = [sum(weight * row[x] for weight, row in zip(coefficients, horizontal, strict=True))
           for coefficients in _DCT for x in range(16)]
    middle = median(low[1:])
    return _bits(coef > middle + 1e-8 for coef in low)


def fingerprint(data: bytes) -> StickerFingerprint | None:
    if Image is None:
        return None
    try:
        with _open(data) as image:
            width, height = image.size
            frames = getattr(image, "n_frames", 1)
            frame = image.convert("RGBA")
            # 先缩小再补方，避免细长画布在扩边时分配过大的内存。
            frame.thumbnail((128, 128), Image.Resampling.LANCZOS)
            frame_width, frame_height = frame.size
            reduced_side = max(frame.size)
            canvas = Image.new("RGB", (reduced_side, reduced_side), "white")
            canvas.paste(frame, ((reduced_side - frame_width) // 2, (reduced_side - frame_height) // 2), frame)
            gray = canvas.convert("L")
            small = list(gray.resize((17, 16), Image.Resampling.LANCZOS).getdata())
            return StickerFingerprint(
                phash=_phash(list(gray.resize((32, 32), Image.Resampling.LANCZOS).getdata())),
                dhash=_bits(small[y + x] > small[y + x + 1] for y in range(0, 272, 17) for x in range(16)),
                color=canvas.resize((4, 4), Image.Resampling.BOX).tobytes(),
                aspect=width / height,
                width=width,
                height=height,
                frames=frames,
            )
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None


def still_png(data: bytes, *, max_side: int = 480) -> bytes | None:
    if Image is None or max_side < 1:
        return None
    try:
        with _open(data) as image:
            frame = image.convert("RGBA")
            frame.info.clear()
            frame.thumbnail((min(max_side, 480),) * 2, Image.Resampling.LANCZOS)
            out = BytesIO()
            frame.save(out, format="PNG")
            result = out.getvalue()
            return result if len(result) <= _MAX_STILL_BYTES else None
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None


class PillowStickerRenderer:
    fingerprint = staticmethod(fingerprint)
    still_png = staticmethod(still_png)
