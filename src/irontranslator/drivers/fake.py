"""An in-memory application with the same behaviour as a real one, for tests and for non-Windows machines."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..errors import IronError
from ..safety import clean
from .base import Node, menu_item


class FakeApp:
    """State plus a function that draws it. `build(app)` returns the main window's children."""

    def __init__(
        self,
        title: str,
        build: Callable[[FakeApp], list[Node]],
        menus: dict[str, dict[str, Callable] | Callable],
        values: dict[str, Any] | None = None,
    ):
        self.title, self.build, self.menus = title, build, menus
        self.values = values or {}
        self.tab = 0
        self.dialogs: list[tuple[int, str, list[Node]]] = []
        self.tables: dict[str, tuple[list[str], list[list[str]]]] = {}
        self.pressed: list[str] = []
        self.running = True
        self.left: Callable[[str], None] = lambda field: None  # called when a control loses the focus
        self.finish: Callable[[], bool] = lambda: True  # called when the driver waits for the program
        self._next = 100

    def open(self, title: str, children: list[Node]) -> None:
        self._next += 1
        self.dialogs.append((self._next, title, children))

    def message(self, title: str, text: str) -> None:
        self.open(title, [Node("Text", text), button("OK", "2", lambda: self.dialogs.pop())])


def button(name: str, automation_id: str, action: Callable[[], Any], enabled: bool = True) -> Node:
    return Node("Button", name, automation_id, patterns={"invoke"}, enabled=enabled, ref=action)


def edit(name: str, automation_id: str, password: bool = False) -> Node:
    return Node("Edit", name, automation_id, patterns={"value"}, password=password)


def combo(name: str, automation_id: str, options: list[str]) -> Node:
    return Node("ComboBox", name, automation_id, patterns={"value"}, ref=options)


def check(name: str, automation_id: str) -> Node:
    return Node("CheckBox", name, automation_id, patterns={"toggle"})


def table(automation_id: str, name: str = "") -> Node:
    return Node("List", name, automation_id, patterns={"selection"})


class FakeDriver:
    def __init__(self, app: FakeApp):
        self.app = app
        self.focused = ""

    def alive(self) -> bool:
        return self.app.running

    def exe(self) -> str:
        return ""

    def windows(self) -> list[Node]:
        if not self.app.running:
            return []
        rect = (0, 0, 640, 420)
        main = Node("Window", self.app.title, "main", enabled=not self.app.dialogs, handle=1, rect=rect)
        front = self.app.dialogs[-1][0] if self.app.dialogs else 0  # as with real modal windows, only one is enabled
        return [
            main,
            *(
                Node("Window", t, handle=h, owned=True, enabled=h == front, rect=(0, 0, 320, 200))
                for h, t, _ in self.app.dialogs
            ),
        ]

    def tree(self, window: Node) -> Node:
        if window.handle == 1:
            children = self.app.build(self.app)
        else:
            children = next((c for h, _, c in self.app.dialogs if h == window.handle), [])
        return Node(
            "Window", window.name, handle=window.handle, rect=window.rect, enabled=window.enabled, children=children
        )

    def menu(self, window: Node, path: list[str]) -> list[Node]:
        if not path:
            return [
                Node("MenuItem", m, patterns={"invoke"}, ref=sub)
                if callable(sub)
                else Node("MenuItem", m, patterns={"expand"})
                for m, sub in self.app.menus.items()
            ]
        submenu = menu_item(self.app.menus.items(), path[0], last=False)
        return [Node("MenuItem", m, patterns={"invoke"}, ref=fn) for m, fn in submenu.items()]

    def invoke_menu(self, window: Node, path: list[str]) -> None:
        item = menu_item(((n.name, n) for n in self.menu(window, path[:-1])), path[-1], last=True)
        self.app.pressed.append(clean(item.name))
        item.ref()

    def close_menus(self, window: Node) -> None: ...

    def focus(self, node: Node) -> None:
        left, self.focused = self.focused, node.automation_id
        if left != self.focused:
            self.app.left(left)

    def invoke(self, node: Node) -> None:
        if not node.enabled:
            raise IronError("ELEMENT_NOT_READY", f"'{node.name}' is disabled right now.")
        self.app.pressed.append(node.name)
        node.ref()

    def select(self, node: Node) -> None:
        self.app.tab = node.ref

    def get_value(self, node: Node) -> Any:
        if node.password:
            raise IronError("ACTION_FAILED", "Password fields are never read.")
        if node.role == "TabItem":
            return self.app.tab == node.ref
        return self.app.values.get(node.automation_id, False if node.role == "CheckBox" else "")

    def set_value(self, node: Node, value: Any) -> None:
        if node.password:
            raise IronError("ACTION_FAILED", "Password fields are never written.")
        if node.role == "ComboBox" and value not in node.ref:
            raise IronError("ACTION_FAILED", f"'{value}' is not in the list.")
        self.focus(node)
        self.app.values[node.automation_id] = value

    def options(self, node: Node) -> list[str]:
        return list(node.ref or [])

    def columns(self, node: Node) -> list[str]:
        # Like a real list view, a table on a hidden tab reports no columns.
        shown = any(n.automation_id == node.automation_id for w in self.windows() for n in self.tree(w).walk())
        return self.app.tables[node.automation_id][0] if shown else []

    def rows(self, node: Node, limit: int, offset: int) -> tuple[list[list[str]], int]:
        rows = self.app.tables[node.automation_id][1]
        return rows[offset : offset + limit], len(rows)

    def close_window(self, window: Node) -> None:
        self.app.dialogs = [d for d in self.app.dialogs if d[0] != window.handle]

    def capture(self, window: Node) -> Any:
        from PIL import Image

        return Image.new("RGB", (window.rect[2], window.rect[3]), "white")

    def click_at(self, window: Node, fx: float, fy: float) -> None:
        self.app.pressed.append(f"click:{fx:.2f},{fy:.2f}")

    def wait_idle(self, window: Node, timeout: float) -> bool:
        return self.app.finish()
