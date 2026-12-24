"""Compare how controls look."""

from __future__ import annotations

import base64
import zlib
from typing import Any


def picture(image: Any) -> str:
    """Which pixels stand out from the background, at full size. "Post 1" and "Post 2" differ in a dozen pixels, so
    anything smaller would take one for the other. The background's own shade does not count: it changes on hover."""
    grey = image.convert("L")
    shades = grey.histogram()
    background = shades.index(max(shades))
    ink = grey.point([255 if abs(v - background) > 48 else 0 for v in range(256)]).convert("1")
    return f"{image.width}x{image.height}:{base64.b64encode(zlib.compress(ink.tobytes(), 9)).decode()}"


def same_picture(a: str, b: str) -> bool:
    if a.partition(":")[0] != b.partition(":")[0]:
        return False
    x, y = (int.from_bytes(zlib.decompress(base64.b64decode(p.partition(":")[2])), "big") for p in (a, b))
    return (x ^ y).bit_count() <= 0.02 * (x | y).bit_count()


def seen_before(image: Any, rect: list[float], looks: list[str]) -> bool:
    """Does this part of the window match any of the pictures?"""
    now = picture(crop(image, rect))
    return any(same_picture(now, x) for x in looks)


def crop(image: Any, rect: list[float]) -> Any:
    w, h = image.size
    x, y, cw, ch = rect
    return image.crop(
        (int(x * w), int(y * h), max(int((x + cw) * w), int(x * w) + 1), max(int((y + ch) * h), int(y * h) + 1))
    )
