"""Reach a screen by replaying its recorded steps, and get back out again."""

from __future__ import annotations

import time

from ..drivers.base import Driver, Node, poll
from ..errors import IronError
from ..identify import flatten, resolve
from ..models import AppModel, Element, Step
from ..pixels import seen_before
from ..safety import SIGN_IN, clean, safe_to_open


class Navigator:
    def __init__(self, driver: Driver, model: AppModel, settle: float = 2.0):
        self.driver, self.model, self.settle = driver, model, settle
        self.elements = model.elements()
        self.stack: list[Node] = [self.ready()]

    @property
    def window(self) -> Node:
        return self.stack[-1]

    def title(self) -> str:
        """What is open, from the main window inwards. This is where programs name the client or the file."""
        names = []
        for window in self.stack:
            root = self.driver.tree(window)
            for n in [root, *(n for n in root.walk() if n.role == "Window")]:
                name = n.name.replace("*", "").strip()  # an asterisk only means that something is not saved yet
                if name and name not in names:
                    names.append(name)
        return " > ".join(names)

    def ready(self) -> Node:
        """The main window, once nothing is in front of it."""
        windows = self.driver.windows()
        if not windows:
            raise IronError("APP_NOT_RUNNING", "The application has no visible window.")
        main = self._main([w for w in windows if w.enabled and not w.owned]) or windows[0]
        others = [w for w in windows if w is not main]
        front = others[-1] if others and not main.enabled else None
        for w in ([front] if front else []) + ([main] if not others else []):
            if SIGN_IN.search(w.name) or (w is front and any(f.node.password for f in flatten(self.driver.tree(w)))):
                raise IronError("SIGN_IN_REQUIRED", f"The application is waiting at '{w.name}'.", window=w.name)
        if not main.enabled:
            name = front.name if front else "a dialog"
            raise IronError("BLOCKED_BY_WINDOW", f"'{name}' is open in the application.", window=name)
        return main

    def _main(self, windows: list[Node]) -> Node | None:
        """Two clients can be open in two windows. Which one is in front must not decide where a write goes."""
        if len(windows) < 2:
            return None
        fit = [w for w in windows if self._fits(w)]
        if len(fit) > 1:
            raise IronError("ELEMENT_AMBIGUOUS", f"{len(fit)} windows of this kind are open. Leave only one open.")
        return fit[0] if fit else None

    def _fits(self, window: Node) -> bool:
        """Does this window have the controls that were mapped on the main one?"""
        mapped = [e for e in self.model.screens[0].elements if not e.looks] if self.model.screens else []
        wanted = {(e.role, e.automation_id or e.name) for e in mapped if e.role != "MenuItem"}
        if wanted:
            here = {(f.node.role, f.node.automation_id or f.node.name) for f in flatten(self.driver.tree(window))}
        else:
            wanted = {e.container[0] if e.container else e.label for e in mapped}
            here = {clean(n.name) for n in self.driver.menu(window, [])}
        return len(wanted & here) * 2 > len(wanted)

    def find_all(self, elements: list[Element]) -> list[Node]:
        """The live controls, in the same order. A screen can take a moment to fill in, so look again before
        calling one missing."""
        end = time.monotonic() + self.settle
        while True:
            try:
                root = self.driver.tree(self.window)
                return [resolve(e, root) for e in elements]
            except IronError as e:
                if e.name != "ELEMENT_NOT_FOUND" or time.monotonic() > end:
                    raise
            time.sleep(0.05)

    def find(self, element: Element) -> Node:
        return self.find_all([element])[0]

    def look(self, element: Element) -> None:
        """A control known only by sight must still look the same, in the same place, before it is clicked."""
        if not seen_before(self.driver.capture(self.window), element.rect, element.looks):
            raise IronError(
                "ELEMENT_NOT_FOUND", f"'{element.label}' does not look the way it did.", element=element.key
            )

    def go(self, steps: list[Step], focus: bool = False) -> None:
        """`focus`: also give each tab the focus, as a click would. A write needs this: some programs go back to the
        tab that had the focus last whenever their window comes to the front."""
        for step in steps:
            element = self.elements[step.element]
            if step.op == "select_tab" and element.role == "TabItem":
                tab = self.find(element)
                self.driver.select(tab)
                if focus:
                    self.driver.focus(tab)
                time.sleep(0.05)
            elif step.op == "open_dialog":
                self.open_dialog(element)
            elif step.op == "invoke":  # a self-drawn tab or button that leads to another view
                self.press(element)
                self.driver.wait_idle(self.window, self.settle)
            else:
                raise IronError("UNSUPPORTED", f"'{step.op}' is not a navigation step.")

    def press(self, element: Element) -> None:
        if element.looks:
            self.look(element)
            x, y, w, h = element.rect
            self.driver.click_at(self.window, x + w / 2, y + h / 2)
        elif element.role == "MenuItem":
            self.driver.invoke_menu(self.stack[0], [*element.container, element.name])
        else:
            self.driver.invoke(self.find(element))

    def open_dialog(self, opener: Element) -> Node:
        """Reading comes this way too, and needs no one's leave. So go by the wording that the program shows now, not by
        what the contract says: a file can be edited. (A menu item is found by its exact wording.)"""
        shown = opener.name if opener.role == "MenuItem" else self.find(opener).name
        if opener.looks or not safe_to_open(shown):
            raise IronError("UNSUPPORTED", f"'{opener.label}' does more than open a dialog.")
        before = {w.handle for w in self.driver.windows()}
        self.press(opener)
        window = poll(lambda: next((w for w in self.driver.windows() if w.handle not in before), None), self.settle)
        if window is None:
            raise IronError("ACTION_FAILED", f"'{opener.label}' opened no window.")
        self.stack.append(window)
        return window

    def close(self, window: Node) -> None:
        def gone() -> bool:
            return window.handle not in {w.handle for w in self.driver.windows()}

        if not gone():
            if not next(w for w in self.driver.windows() if w.handle == window.handle).enabled:
                # It is asking something. Closing the window underneath would answer for the person.
                raise IronError("BLOCKED_BY_WINDOW", f"'{window.name}' is waiting for an answer.", window=window.name)
            self.driver.close_window(window)
            if not poll(gone, self.settle):
                raise IronError("ACTION_FAILED", f"'{window.name}' did not close.", window=window.name)
        self.stack = [w for w in self.stack if w.handle != window.handle]

    def leave(self) -> None:
        """Close the dialogs this navigation opened, newest first."""
        while len(self.stack) > 1:
            self.close(self.stack[-1])
