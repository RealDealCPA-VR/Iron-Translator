"""Compare how controls look."""

from __future__ import annotations

from typing import Any


def dhash(image: Any) -> str:
    """64 bits that describe how a picture looks. Small rendering differences change few of them."""
    small = image.convert("L").resize((9, 8))
    px = list(small.tobytes())
    bits = "".join("1" if px[r * 9 + c] > px[r * 9 + c + 1] else "0" for r in range(8) for c in range(8))
    return f"{int(bits, 2):016x}"


def distance(a: str, b: str) -> int:
    return (int(a, 16) ^ int(b, 16)).bit_count()


def crop(image: Any, rect: list[float]) -> Any:
    w, h = image.size
    x, y, cw, ch = rect
    return image.crop(
        (int(x * w), int(y * h), max(int((x + cw) * w), int(x * w) + 1), max(int((y + ch) * h), int(y * h) + 1))
    )
