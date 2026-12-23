"""Reach a screen by replaying its recorded steps, and get back out again."""

from __future__ import annotations

import time

from ..drivers.base import Driver, Node
from ..errors import IronError
from ..identify import flatten, resolve
from ..models import AppModel, Element, Step
from ..safety import SIGN_IN, clean


class Navigator:
    def __init__(self, driver: Driver, model: AppModel, settle: float = 2.0):
        self.driver, self.settle = driver, settle
        self.elements = model.elements()
        self.stack: list[Node] = [self.ready()]

    @property
    def window(self) -> Node:
        return self.stack[-1]

    def wait(self, check, timeout: float | None = None):
        end = time.monotonic() + (self.settle if timeout is None else timeout)
        while True:
            result = check()
            if result or time.monotonic() > end:
                return result
            time.sleep(0.05)

    def ready(self) -> Node:
        """The main window, once nothing is in front of it."""
        windows = self.driver.windows()
        if not windows:
            raise IronError("APP_NOT_RUNNING", "The application has no visible window.")
        main, others = windows[0], windows[1:]
        front = others[-1] if others and not main.enabled else None
        for w in ([front] if front else []) + ([main] if not others else []):
            if SIGN_IN.search(w.name) or (w is front and any(f.node.password for f in flatten(self.driver.tree(w)))):
                raise IronError("SIGN_IN_REQUIRED", f"The application is waiting at '{w.name}'.", window=w.name)
        if not main.enabled:
            name = front.name if front else "a dialog"
            raise IronError("BLOCKED_BY_WINDOW", f"'{name}' is open in the application.", window=name)
        return main

    def element(self, key: str) -> Element:
        if key not in self.elements:
            raise IronError("ELEMENT_NOT_FOUND", f"'{key}' is not in the contract.")
        return self.elements[key]

    def find(self, element: Element) -> Node:
        return resolve(element, self.driver.tree(self.window))

    def go(self, steps: list[Step]) -> None:
        for step in steps:
            element = self.element(step.element)
            if step.op == "select_tab":
                self.driver.select(self.find(element))
                time.sleep(0.05)
            elif step.op == "open_dialog":
                self.open_dialog(element)
            else:
                raise IronError("UNSUPPORTED", f"'{step.op}' is not a navigation step.")

    def press(self, element: Element) -> None:
        if element.role == "MenuItem":
            self.driver.invoke_menu(self.stack[0], [*element.container, clean(element.name)])
        else:
            self.driver.invoke(self.find(element))

    def open_dialog(self, opener: Element) -> Node:
        before = {w.handle for w in self.driver.windows()}
        self.press(opener)
        window = self.wait(lambda: next((w for w in self.driver.windows() if w.handle not in before), None))
        if window is None:
            raise IronError("ACTION_FAILED", f"'{opener.label}' opened no window.")
        self.stack.append(window)
        return window

    def close(self, window: Node) -> None:
        def gone() -> bool:
            return window.handle not in {w.handle for w in self.driver.windows()}

        if not gone():
            self.driver.close_window(window)
            if not self.wait(gone):
                raise IronError("ACTION_FAILED", f"'{window.name}' did not close.", window=window.name)
        self.stack = [w for w in self.stack if w.handle != window.handle]

    def leave(self) -> None:
        """Close the dialogs this navigation opened, newest first."""
        while len(self.stack) > 1:
            self.close(self.stack[-1])
