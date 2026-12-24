"""What a UI driver must do. The Windows driver and the in-memory test driver behave the same way."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..errors import IronError
from ..safety import clean, opens_dialog


def poll(check: Callable[[], Any], timeout: float) -> Any:
    """Ask until the answer is truthy or time is up. Returns the last answer."""
    end = time.monotonic() + timeout
    while True:
        result = check()
        if result or time.monotonic() > end:
            return result
        time.sleep(0.05)


@dataclass
class Node:
    """A live control. `ref` belongs to the driver that produced it and is valid only for a moment."""

    role: str
    name: str = ""
    automation_id: str = ""
    class_name: str = ""
    patterns: set[str] = field(default_factory=set)
    enabled: bool = True
    password: bool = False
    read_only: bool = False
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)  # x, y, width, height
    children: list[Node] = field(default_factory=list)
    ref: Any = None
    handle: int = 0  # identifies a window while it is open
    owned: bool = False  # a dialog, rather than a window in its own right

    def walk(self) -> Iterator[Node]:
        yield self
        for child in self.children:
            yield from child.walk()


def menu_item[T](items: Iterable[tuple[str, T]], name: str, last: bool) -> T:
    """The item with this name. The last one must match to the letter: "Recalculate" acts at once, and
    "Recalculate..." asks first."""
    named = [(text, item) for text, item in items if (text if last else clean(text)) == name]
    if len(named) > 1 and not last:  # a "Print" submenu beside "Print..."
        named = [(text, item) for text, item in named if not opens_dialog(text)] or named
    found = [item for _, item in named]
    if not found:
        raise IronError("ELEMENT_NOT_FOUND", f"Menu '{clean(name)}' was not found.")
    if len(found) > 1:
        raise IronError("ELEMENT_AMBIGUOUS", f"{len(found)} menu items are called '{clean(name)}'.")
    return found[0]


class Driver(Protocol):
    def windows(self) -> list[Node]:
        """Top-level and owned windows of the application, main window first. Children are not loaded."""

    def tree(self, window: Node) -> Node: ...

    def menu(self, window: Node, path: list[str]) -> list[Node]:
        """Items of the menu at `path`; the menu bar itself when `path` is empty."""

    def invoke_menu(self, window: Node, path: list[str]) -> None: ...

    def close_menus(self, window: Node) -> None: ...

    def focus(self, node: Node) -> None:
        """Move the focus here, which lets the program take in the field that had it."""

    def invoke(self, node: Node) -> None: ...

    def select(self, node: Node) -> None: ...

    def get_value(self, node: Node) -> Any: ...

    def set_value(self, node: Node, value: Any) -> None: ...

    def options(self, node: Node) -> list[str]: ...

    def columns(self, node: Node) -> list[str]: ...

    def rows(self, node: Node, limit: int, offset: int) -> tuple[list[list[str]], int]: ...

    def close_window(self, window: Node) -> None: ...

    def capture(self, window: Node) -> Any:
        """A PIL image of the window only, never of the rest of the desktop."""

    def click_at(self, window: Node, fx: float, fy: float) -> None:
        """Click at a fraction of the window's width and height."""

    def wait_idle(self, window: Node, timeout: float) -> bool:
        """Wait until the program has handled the last action. False if it is still busy."""

    def alive(self) -> bool: ...

    def exe(self) -> str:
        """Path of the running program, or an empty string if there is none."""
