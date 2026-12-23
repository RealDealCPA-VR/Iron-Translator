"""Walk an application and map its screens.

It looks at the main window, switches tabs, lists menus, and opens the dialogs that an ellipsis marks as
"asks for more first". It closes every dialog with its close box, never OK, and presses nothing else.
Field values and table rows are not recorded: only the shape of the application is."""

from __future__ import annotations

import time
from typing import Literal

from ..drivers.base import Driver, Node, poll
from ..errors import IronError
from ..identify import FIELD_ROLES, TABLE_ROLES, Flat, flatten, slug
from ..models import AppIdentity, AppModel, Element, Risk, Screen, Step
from ..safety import SIGN_IN, classify, clean, needs_approval, safe_to_open

ExploreMode = Literal["observe", "navigate"]


class Explorer:
    def __init__(
        self,
        driver: Driver,
        app: AppIdentity,
        mode: ExploreMode = "navigate",
        max_actions: int = 300,
        max_seconds: float = 120,
        settle: float = 2.0,
    ):
        self.driver, self.mode, self.settle = driver, mode, settle
        self.model = AppModel(app=app, policy=mode)
        self.actions_left = max_actions
        self.deadline = time.monotonic() + max_seconds
        self.main_handle = 0

    # ---- entry point -------------------------------------------------------------------------------------

    def run(self) -> AppModel:
        main = self._main()
        if not main.enabled:
            others = [w.name for w in self.driver.windows()[1:]]
            raise IronError("BLOCKED_BY_WINDOW", f"Close {others or 'the open dialog'} before exploring.")
        self.main_handle = main.handle
        screen = Screen(id="main", title=self._title(main), kind="main")
        self.model.screens.append(screen)
        menus = self._menus(main, screen)
        common = self._tabs(main, screen, [], set())
        self._record(screen, common)
        screen.elements += menus
        if self.mode == "navigate":
            for s in list(self.model.screens):
                self._dialogs(s)
        return self.model

    # ---- helpers -----------------------------------------------------------------------------------------

    def _main(self) -> Node:
        windows = self.driver.windows()
        if not windows:
            raise IronError("APP_NOT_RUNNING", "The application has no visible window.")
        return next((w for w in windows if w.handle == self.main_handle), windows[0])

    def _title(self, window: Node) -> str:
        """Titles often carry the open file or client ("Smith, John - Ledger"). Keep the program's part."""
        parts = [p.strip() for p in window.name.split(" - ")]
        known = f"{self.model.app.product} {self.model.app.name}".lower()
        return next((p for p in parts if p and p.lower() in known), parts[-1] if len(parts) > 1 else window.name)

    def _spend(self) -> bool:
        if self.actions_left <= 0 or time.monotonic() > self.deadline:
            note = "Exploration stopped at its action or time limit; the map is incomplete."
            if note not in self.model.notes:
                self.model.notes.append(note)
            return False
        self.actions_left -= 1
        return True

    def _steady(self, window: Node) -> Node:
        """A screen can fill in after it appears. Look until two looks agree."""
        seen: list = []

        def look() -> Node | None:
            root = self.driver.tree(window)
            seen.append([f.signature for f in flatten(root)])
            return root if seen[-1:] == seen[-2:-1] else None

        return poll(look, self.settle) or self.driver.tree(window)

    def _screen_id(self, title: str) -> str:
        base = slug(title) or "screen"
        taken = {s.id for s in self.model.screens}
        return base if base not in taken else next(f"{base}_{i}" for i in range(2, 999) if f"{base}_{i}" not in taken)

    # ---- recording ---------------------------------------------------------------------------------------

    def _record(self, screen: Screen, flats: list[Flat]) -> None:
        window = self._window_rect
        taken = {e.key for e in screen.elements}
        params = {e.param for e in screen.elements if e.param}
        for f in flats:
            n, facts = f.node, self._look(f)
            if n.role in TABLE_ROLES and not self._is_table(n):
                continue
            name = n.name
            if facts["name_is_value"]:
                name, f.label = "", f.label if f.label != clean(name) else ""
            key = _key(screen.id, f)
            key = key if key not in taken else next(f"{key}#{i}" for i in range(2, 999) if f"{key}#{i}" not in taken)
            taken.add(key)
            param = ""
            if n.role in FIELD_ROLES:
                stem = slug(f.label) or _strip_prefix(n.automation_id) or f"field_{len(params) + 1}"
                param = (
                    stem
                    if stem not in params
                    else next(f"{stem}_{i}" for i in range(2, 999) if f"{stem}_{i}" not in params)
                )
                params.add(param)
            element = Element(
                key=key,
                screen=screen.id,
                role=n.role,
                name=name,
                label=f.label,
                param=param,
                automation_id=n.automation_id,
                class_name=n.class_name,
                container=f.container,
                index=f.index,
                siblings=f.siblings,
                patterns=sorted(n.patterns),
                password=n.password,
                read_only=n.read_only,
                risk=self._risk(n.role, f.label),
                rect=_relative(n.rect, window),
                options=facts["options"],
                columns=facts["columns"],
            )
            screen.elements.append(element)

    def _look(self, flat: Flat) -> dict:
        """Read what only a visible control can tell. A table on a hidden tab reports no columns at all, so tabs
        call this while each one is showing and the answer is kept until the control is recorded."""
        n = flat.node
        if flat.facts is None:
            flat.facts = {
                "name_is_value": n.role in {"Edit", "Document", "ComboBox"} and bool(n.name) and self._name_is_value(n),
                "options": self.driver.options(n)
                if n.role == "ComboBox" and self.mode == "navigate" and n.enabled
                else [],
                "columns": self.driver.columns(n) if n.role in TABLE_ROLES else [],
            }
        return flat.facts

    @staticmethod
    def _risk(role: str, label: str) -> Risk:
        if role in FIELD_ROLES:
            return Risk.WRITE
        if role in TABLE_ROLES:
            return Risk.READ
        return Risk.NAVIGATE if role == "TabItem" else classify(label)

    def _is_table(self, node: Node) -> bool:
        return node.role != "List" or bool(node.patterns & {"selection", "grid", "items"})

    def _name_is_value(self, node: Node) -> bool:
        if node.password:
            return False
        try:
            return str(self.driver.get_value(node)).strip() == node.name.strip()
        except IronError:
            return False

    def _note_gaps(self, root: Node) -> None:
        """Say what the map leaves out, so that a missing tool is not a surprise."""
        area = max(root.rect[2] * root.rect[3], 1)
        for n in root.walk():
            name = n.automation_id or n.class_name
            if "SysDateTimePick" in n.class_name:
                note = f"The date box '{name}' gets no tool: it takes no text from automation."
            elif n.role in {"Pane", "Custom"} and not n.children and n.rect[2] * n.rect[3] > area * 0.2:
                note = (
                    f"The area '{n.name or name}' draws its own content, so automation cannot see inside it. "
                    "Use `iron explore --vision` to map it."
                )
            else:
                continue
            if note not in self.model.notes:
                self.model.notes.append(note)

    # ---- tabs --------------------------------------------------------------------------------------------

    def _tabs(self, window: Node, parent: Screen, entry: list[Step], handled: set) -> list[Flat]:
        """Visit each tab. What appears on every tab belongs to the parent; the rest belongs to that tab."""
        root = self._steady(window)
        self._window_rect = root.rect
        self._note_gaps(root)
        flats = flatten(root)
        items = [f for f in flats if f.node.role == "TabItem" and f.signature not in handled]
        if self.mode == "observe" or len(items) < 2:
            return flats
        items = [f for f in items if f.container == items[0].container]
        handled = handled | {f.signature for f in items}
        start = next((f for f in items if self._selected(f.node)), items[0])
        seen: list[tuple[Flat, Screen, list[Flat]]] = []
        for item in items:
            if not self._spend():
                break
            self.driver.select(self._again(window, item))
            screen = Screen(id=self._screen_id(item.label), title=item.label, kind="tab", parent=parent.id)
            self.model.screens.append(screen)
            screen.entry = [*entry, Step(op="select_tab", element=_key(parent.id, item))]
            own = self._tabs(window, screen, screen.entry, handled)
            for f in own:
                self._look(f)
            seen.append((item, screen, own))
        self.driver.select(self._again(window, start))
        common = set.intersection(*({f.signature for f in own} for _, _, own in seen)) if seen else set()
        for _, screen, own in seen:
            self._record(screen, [f for f in own if f.signature not in common])
        return [f for f in flatten(self.driver.tree(window)) if f.signature in common]

    def _selected(self, node: Node) -> bool:
        try:
            return bool(self.driver.get_value(node))
        except IronError:
            return False

    def _again(self, window: Node, flat: Flat) -> Node:
        found = next((f.node for f in flatten(self.driver.tree(window)) if f.signature == flat.signature), None)
        if found is None:
            raise IronError("ELEMENT_NOT_FOUND", f"'{flat.label}' disappeared while exploring.")
        return found

    # ---- menus -------------------------------------------------------------------------------------------

    def _menus(self, window: Node, screen: Screen) -> list[Element]:
        if self.mode == "observe":
            return []
        found: list[Element] = []

        def visit(path: list[str]) -> None:
            if not self._spend():
                return
            for i, item in enumerate(self.driver.menu(window, path)):
                label = clean(item.name)
                if not label:
                    continue
                if "expand" in item.patterns or any(c.role == "MenuItem" for c in item.children):
                    if len(path) < 4:
                        visit([*path, label])
                    continue
                key = f"main/menuitem:{'.'.join(slug(p) for p in [*path, label])}"
                found.append(
                    Element(
                        key=key,
                        screen=screen.id,
                        role="MenuItem",
                        name=item.name,
                        label=label,
                        automation_id=item.automation_id,
                        container=path,
                        index=i,
                        patterns=sorted(item.patterns),
                        risk=classify(label),
                    )
                )

        try:
            visit([])
        finally:
            self.driver.close_menus(window)
        return found

    # ---- dialogs -----------------------------------------------------------------------------------------

    def _dialogs(self, screen: Screen) -> None:
        for e in list(screen.elements):
            if e.role not in {"Button", "MenuItem", "Hyperlink"}:
                continue
            if not safe_to_open(e.name):
                if needs_approval(e.risk):
                    self.model.skipped.append({"element": e.key, "label": e.label, "reason": f"risk: {e.risk}"})
                continue
            if not self._spend():
                return
            self._open(screen, e)

    def _open(self, screen: Screen, opener: Element) -> None:
        from ..runtime.navigate import Navigator  # the runtime's own steps, so the map replays exactly

        nav = Navigator(self.driver, self.model, settle=self.settle)
        step = Step(op="open_dialog", element=opener.key)
        try:
            nav.go(screen.entry)
            window = nav.open_dialog(opener)
        except IronError as e:
            self.model.skipped.append({"element": opener.key, "label": opener.label, "reason": e.message})
            return
        dialog = Screen(
            id=self._screen_id(window.name or opener.label),
            title=window.name or opener.label,
            kind="dialog",
            parent=screen.id,
            entry=[*screen.entry, step],
        )
        self.model.screens.append(dialog)
        tree = self._steady(window)
        self._window_rect = tree.rect
        self._note_gaps(tree)
        self._record(dialog, flatten(tree))
        if SIGN_IN.search(window.name) or any(e.password for e in dialog.elements):
            self.model.notes.append(f"'{window.name}' asks for credentials; a person must complete it.")
        nav.close(window)


def _key(screen_id: str, flat: Flat) -> str:
    """Win32 control numbers get reused between releases, so they make poor names."""
    n = flat.node
    stem = slug("" if n.automation_id.isdigit() else n.automation_id) or slug(flat.label) or str(flat.index)
    return f"{screen_id}/{n.role.lower()}:{stem}"


def _strip_prefix(automation_id: str) -> str:
    """txtClientName -> client_name"""
    parts = slug(automation_id).split("_")
    if len(parts) > 1 and len(parts[0]) <= 3:
        parts = parts[1:]
    return "" if automation_id.isdigit() else "_".join(parts)


def _relative(rect: tuple[int, int, int, int], window: tuple[int, int, int, int]) -> list[float]:
    wx, wy, ww, wh = window
    if not ww or not wh or not rect[2]:
        return []
    return [round(v, 4) for v in ((rect[0] - wx) / ww, (rect[1] - wy) / wh, rect[2] / ww, rect[3] / wh)]
