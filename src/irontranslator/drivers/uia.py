"""Windows UI Automation driver. It acts through control patterns and window messages, so it does not move the
mouse or need the window in front (vision mode does).

A window is read one level at a time, and reading stops at tables: a list can hold a million rows, and only
`rows` has any business with them."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psutil

from ..errors import IronError
from ..safety import clean
from .base import Node, menu_item, poll

if sys.platform != "win32":  # pragma: no cover
    raise ImportError("The UI Automation driver needs Windows.")

# UI Automation clients should not run on a single-threaded apartment.
sys.coinit_flags = 0  # type: ignore[attr-defined]  # COINIT_MULTITHREADED

import comtypes  # noqa: E402
import comtypes.client  # noqa: E402

comtypes.client.GetModule("UIAutomationCore.dll")
from comtypes.gen import UIAutomationClient as U  # noqa: E402

ROLES = {
    getattr(U, n): n.removeprefix("UIA_").removesuffix("ControlTypeId")
    for n in dir(U)
    if n.startswith("UIA_") and n.endswith("ControlTypeId")
}
PATTERNS = {
    "invoke": (U.UIA_InvokePatternId, U.UIA_IsInvokePatternAvailablePropertyId, U.IUIAutomationInvokePattern),
    "value": (U.UIA_ValuePatternId, U.UIA_IsValuePatternAvailablePropertyId, U.IUIAutomationValuePattern),
    "toggle": (U.UIA_TogglePatternId, U.UIA_IsTogglePatternAvailablePropertyId, U.IUIAutomationTogglePattern),
    "expand": (
        U.UIA_ExpandCollapsePatternId,
        U.UIA_IsExpandCollapsePatternAvailablePropertyId,
        U.IUIAutomationExpandCollapsePattern,
    ),
    "select": (
        U.UIA_SelectionItemPatternId,
        U.UIA_IsSelectionItemPatternAvailablePropertyId,
        U.IUIAutomationSelectionItemPattern,
    ),
    "selection": (
        U.UIA_SelectionPatternId,
        U.UIA_IsSelectionPatternAvailablePropertyId,
        U.IUIAutomationSelectionPattern,
    ),
    "range": (
        U.UIA_RangeValuePatternId,
        U.UIA_IsRangeValuePatternAvailablePropertyId,
        U.IUIAutomationRangeValuePattern,
    ),
    "grid": (U.UIA_GridPatternId, U.UIA_IsGridPatternAvailablePropertyId, U.IUIAutomationGridPattern),
    "table": (U.UIA_TablePatternId, U.UIA_IsTablePatternAvailablePropertyId, U.IUIAutomationTablePattern),
    "items": (
        U.UIA_ItemContainerPatternId,
        U.UIA_IsItemContainerPatternAvailablePropertyId,
        U.IUIAutomationItemContainerPattern,
    ),
}
LEGACY = (U.UIA_LegacyIAccessiblePatternId, None, U.IUIAutomationLegacyIAccessiblePattern)  # what old controls offer
ROW_ROLES = {"DataItem", "ListItem", "TreeItem"}
# Nothing inside these belongs to the screen's structure: it is data, or the control's own plumbing.
CLOSED = {
    *("DataGrid", "Table", "List", "Tree", "Header", "TitleBar", "ScrollBar", "Text", "Edit", "Document"),
    *("Button", "CheckBox", "RadioButton", "Hyperlink", "Image", "Slider", "ProgressBar", "Thumb"),
}
_PROPS = [
    U.UIA_ControlTypePropertyId,
    U.UIA_NamePropertyId,
    U.UIA_AutomationIdPropertyId,
    U.UIA_ClassNamePropertyId,
    U.UIA_IsEnabledPropertyId,
    U.UIA_IsPasswordPropertyId,
    U.UIA_BoundingRectanglePropertyId,
    U.UIA_NativeWindowHandlePropertyId,
    U.UIA_ValueIsReadOnlyPropertyId,
    *(p[1] for p in PATTERNS.values()),
]

user32 = ctypes.windll.user32
user32.SetProcessDPIAware()
for _name in ("GetMenu", "GetSubMenu", "GetParent", "GetWindow", "GetForegroundWindow", "WindowFromPoint"):
    getattr(user32, _name).restype = ctypes.c_void_p  # handles are pointers; the default would truncate them


class UiaDriver:
    def __init__(self, pid: int, action_timeout: float = 4.0):
        self.pid = pid
        self.action_timeout = action_timeout
        self._proc = psutil.Process(pid)
        self._exe = self._proc.exe()
        self._uia = comtypes.CoCreateInstance(U.CUIAutomation8._reg_clsid_, interface=U.IUIAutomation2)
        # Otherwise even a read brings the program to the front, and what a person is typing lands in it.
        self._uia.AutoSetFocus = False
        self._uia.ConnectionTimeout = 3000
        self._uia.TransactionTimeout = 8000
        self._level = self._request(U.TreeScope_Element | U.TreeScope_Children)
        self._shallow = self._request(U.TreeScope_Element)

    # ---- attach and launch -------------------------------------------------------------------------------

    @classmethod
    def attach(cls, exe: str | Path) -> UiaDriver:
        """Attach to the running program at this path, or with this file name if no path matches."""
        want = Path(exe)
        by_name = len(want.parts) == 1
        if not by_name:
            want = want.resolve()
        drivers = []
        for p in psutil.process_iter(["pid", "exe", "name"]):
            path = p.info["exe"]
            if path and (Path(path) == want or (by_name and Path(path).name.lower() == want.name.lower())):
                try:
                    driver = cls(p.info["pid"])
                except psutil.NoSuchProcess:  # it closed since it was listed
                    continue
                if driver._hwnds():
                    drivers.append(driver)
        if len(drivers) > 1:  # they may have different companies or clients open
            raise IronError("SEVERAL_COPIES", f"{len(drivers)} copies of {want.name} are running.")
        if not drivers or not drivers[0].windows():
            raise IronError("APP_NOT_RUNNING", f"{want.name} is not running with a visible window.")
        return drivers[0]

    @classmethod
    def launch(cls, exe: str | Path, args: list[str] | None = None, wait: float = 20.0) -> UiaDriver:
        exe = Path(exe).resolve()
        proc = subprocess.Popen([str(exe), *(args or [])], cwd=exe.parent)
        end = time.monotonic() + wait
        while time.monotonic() < end:
            if proc.poll() is not None:
                raise IronError("APP_NOT_RUNNING", f"{exe.name} exited with code {proc.returncode} at start.")
            try:
                driver = cls(proc.pid)
                if driver.windows():
                    return driver
            except (IronError, psutil.NoSuchProcess):
                pass  # it is still loading, or it has just closed, which the next round reports
            time.sleep(0.15)
        raise IronError("APP_NOT_RUNNING", f"{exe.name} showed no window within {wait:.0f} s.")

    def alive(self) -> bool:
        return self._proc.is_running()

    def exe(self) -> str:
        return self._exe

    # ---- reading -----------------------------------------------------------------------------------------

    def _request(self, scope: int) -> Any:
        request = self._uia.CreateCacheRequest()
        for prop in _PROPS:
            request.AddProperty(prop)
        request.TreeScope = scope
        return request

    def _hwnds(self) -> list[int]:
        found: list[int] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def visit(hwnd, _):
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
            if pid.value == self.pid and user32.IsWindowVisible(ctypes.c_void_p(hwnd)):
                rect = _hwnd_rect(hwnd)
                if rect[2] > 1 and rect[3] > 1:
                    found.append(hwnd)
            return True

        user32.EnumWindows(visit, None)
        return found

    def _restore(self) -> None:
        """A minimized window hides its controls. Bring it back behind the others, without taking the focus."""
        small = [h for h in self._hwnds() if user32.IsIconic(ctypes.c_void_p(h))]
        for h in small:
            user32.ShowWindowAsync(ctypes.c_void_p(h), 4)  # SW_SHOWNOACTIVATE
        if small:
            poll(lambda: not any(user32.IsIconic(ctypes.c_void_p(h)) for h in small), 2)

    def windows(self) -> list[Node]:
        self._restore()
        hwnds = self._hwnds()
        # An owned window (a dialog) comes after its owner; menus and tooltips are not windows to us.
        owned = {h: bool(user32.GetWindow(ctypes.c_void_p(h), 4)) for h in hwnds}
        nodes, silent = [], 0
        for h in sorted(hwnds, key=lambda x: owned[x]):
            try:
                node = self._node(self._uia.ElementFromHandleBuildCache(ctypes.c_void_p(h), self._shallow))
            except comtypes.COMError:
                silent += 1
                continue
            # Many old programs show message boxes with an empty title bar. A window with no title bar at all is
            # something else, such as an open WPF menu.
            titled = user32.GetWindowLongW(ctypes.c_void_p(h), -16) & 0x00C00000 == 0x00C00000  # WS_CAPTION
            if node.role in {"Window", "Pane"} and (node.name or titled):
                # A window behind a modal one is disabled. Ask Windows: WPF still calls such a window enabled.
                node.owned = owned[h]
                node.enabled = bool(user32.IsWindowEnabled(ctypes.c_void_p(h)))
                nodes.append(node)
        if silent and not nodes and self.alive() and self._hwnds():
            raise IronError("NOT_RESPONDING", "The application is not answering.")
        return nodes

    def tree(self, window: Node) -> Node:
        try:
            return self._read(window.ref)
        except comtypes.COMError as e:
            raise IronError("BACKEND_ERROR", f"Could not read the window '{window.name}': {e}") from e

    def _read(self, el: Any) -> Node:
        el = el.BuildUpdatedCache(self._level)
        node = self._node(el)
        for child in _elements(el.GetCachedChildren()):
            shallow = self._node(child)
            node.children.append(shallow if shallow.role in CLOSED else self._read(child))
        box = next((c for c in node.children if c.role == "Edit"), None)
        if node.role == "ComboBox" and box and any(c.role == "Spinner" for c in node.children):
            # A WinForms number box calls itself a combo box, and its value lives in the text box inside it.
            node.role, node.ref, node.children = "Spinner", box.ref, []
            node.patterns, node.read_only = box.patterns, box.read_only
        return node

    def _node(self, el: Any) -> Node:
        get = el.GetCachedPropertyValue
        r = el.CachedBoundingRectangle
        hwnd = el.CachedNativeWindowHandle
        auto_id = el.CachedAutomationId or ""
        if auto_id.lstrip("-").isdigit() and hwnd and int(auto_id) == int(hwnd):
            auto_id = ""  # a window handle posing as an id: different on every run
        node = Node(
            role=ROLES.get(el.CachedControlType, "Custom"),
            name=el.CachedName or "",
            automation_id=auto_id,
            class_name=stable_class(el.CachedClassName or ""),
            patterns={n for n, p in PATTERNS.items() if get(p[1])},
            enabled=bool(el.CachedIsEnabled),
            password=bool(el.CachedIsPassword),
            rect=(r.left, r.top, r.right - r.left, r.bottom - r.top),
            ref=el,
            handle=int(hwnd or 0),
        )
        node.read_only = "value" in node.patterns and bool(get(U.UIA_ValueIsReadOnlyPropertyId))
        return node

    def _pattern(self, node: Node, name: str) -> Any:
        pattern_id, _, iface = LEGACY if name == "legacy" else PATTERNS[name]
        raw = node.ref.GetCurrentPattern(pattern_id)
        if not raw:
            raise IronError("ACTION_FAILED", f"'{node.name}' does not support {name}.")
        return raw.QueryInterface(iface)

    # ---- menus -------------------------------------------------------------------------------------------

    def _submenu(self, node: Node) -> list[Node]:
        """Direct items of a menu: under the item itself, or in a popup window of the process."""
        fresh = self.tree(node)
        found = [n for c in fresh.children for n in _top_items(c)]
        if found:
            return found
        for h in self._hwnds():
            try:
                top = self._read(self._uia.ElementFromHandle(ctypes.c_void_p(h)))
            except comtypes.COMError:
                continue
            if top.role == "Menu":
                found = [n for c in top.children for n in _top_items(c)]
        return found

    def menu(self, window: Node, path: list[str]) -> list[Node]:
        classic = self._classic_menu(window, path)
        if classic is not None:
            return [
                Node(role="MenuItem", name=text, enabled=on, patterns={"expand"} if sub else {"invoke"})
                for text, _, sub, on in classic
            ]
        bars = [n for n in self.tree(window).walk() if n.role in {"MenuBar", "Menu"}]
        items = [n for bar in bars for c in bar.children for n in _top_items(c)]
        for name in path:
            item = menu_item(((n.name, n) for n in items), name, last=False)
            items = self._submenu(item)  # WinForms lists the items without opening the menu
            if not items and "expand" in item.patterns:  # only ever expand: this may be a command, not a menu
                self._act(lambda it=item: self._pattern(it, "expand").Expand())
                items = poll(lambda it=item: self._submenu(it), 2.0) or []
        return items

    def _classic_menu(self, window: Node, path: list[str]) -> list[tuple[str, int, int, bool]] | None:
        """Items of a Win32 menu as (text, command id, submenu, enabled), read without opening it."""
        hwnd = window.ref.CachedNativeWindowHandle
        handle = user32.GetMenu(ctypes.c_void_p(hwnd)) if hwnd else 0
        if not handle:
            return None
        user32.SendMessageW(ctypes.c_void_p(hwnd), 0x0116, ctypes.c_void_p(handle), 0)  # WM_INITMENU
        items = _menu_items(handle)
        for name in path:
            position = menu_item(((x[0], i) for i, x in enumerate(items) if x[2]), name, last=False)
            sub = items[position][2]
            # The application fills in and enables items when it is told the menu is about to open.
            user32.SendMessageW(ctypes.c_void_p(hwnd), 0x0117, ctypes.c_void_p(sub), position)  # WM_INITMENUPOPUP
            items = _menu_items(sub)
        return [x for x in items if x[0]]

    def invoke_menu(self, window: Node, path: list[str]) -> None:
        *parents, leaf = path
        classic = self._classic_menu(window, parents)
        if classic is not None:
            item = menu_item(((x[0], x) for x in classic), leaf, last=True)
            if not item[3]:
                raise IronError("ELEMENT_NOT_READY", f"Menu '{' > '.join(path)}' is disabled right now.")
            user32.PostMessageW(ctypes.c_void_p(window.ref.CachedNativeWindowHandle), 0x0111, item[1], 0)
            return
        item = menu_item(((n.name, n) for n in self.menu(window, parents)), leaf, last=True)
        self._require_enabled(item)
        if not parents or not window.class_name.startswith("WindowsForms"):
            self.invoke(item)
            return
        # WinForms: open the menu for real, then post a click to the drop-down's own window. The drop-down
        # closes by itself if another program takes the focus. Until the last click nothing has been chosen,
        # so opening it again is safe.
        end = time.monotonic() + 2 * self.action_timeout
        while time.monotonic() < end:
            node = self._open_to(window, path)
            if node is not None:
                _post_click(self._popup_at(node), node.rect)
                return
        raise IronError("ACTION_FAILED", f"Menu '{path[0]}' did not stay open.")

    def _open_to(self, window: Node, path: list[str]) -> Node | None:
        """Open menus until the last item of `path` is on screen, and return that item."""

        def shown(depth: int) -> Node | None:
            named = ((n.name, n) for n in self.menu(window, path[:depth]))
            node = menu_item(named, path[depth], last=depth == len(path) - 1)
            return node if self._popup_at(node) else None

        self.invoke(menu_item(((n.name, n) for n in self.menu(window, [])), path[0], last=False))
        for depth in range(1, len(path)):
            node = poll(lambda d=depth: shown(d), 1.0)
            if node is None or depth == len(path) - 1:
                return node
            _post_click(self._popup_at(node), node.rect)
        return None

    def _popup_at(self, node: Node) -> int:
        cx, cy = node.rect[0] + node.rect[2] // 2, node.rect[1] + node.rect[3] // 2
        for h in self._hwnds():
            x, y, w, hgt = _hwnd_rect(h)
            untitled = user32.GetWindowTextLengthW(ctypes.c_void_p(h)) == 0
            if untitled and node.rect[2] and x <= cx < x + w and y <= cy < y + hgt:
                return h
        return 0

    def close_menus(self, window: Node) -> None:
        for n in self.tree(window).walk():
            if n.role == "MenuItem" and "expand" in n.patterns and n.name != "System":
                try:
                    p = self._pattern(n, "expand")
                    if p.CurrentExpandCollapseState == U.ExpandCollapseState_Expanded:
                        p.Collapse()
                except (comtypes.COMError, IronError):
                    pass

    # ---- actions -----------------------------------------------------------------------------------------

    def wait_idle(self, window: Node, timeout: float) -> bool:
        """Wait until the program has dealt with what it was sent, or is waiting in a dialog of its own."""
        answer = ctypes.c_size_t()
        for _ in range(2):  # Windows delivers this message ahead of a posted click, so the second one counts
            time.sleep(0.05)
            hwnd, ms = ctypes.c_void_p(window.handle), int(timeout * 1000)
            done = user32.SendMessageTimeoutW(hwnd, 0, None, None, 0, ms, ctypes.byref(answer))  # WM_NULL
            if not done and user32.IsWindow(hwnd):
                return False
        return True

    def _act(self, fn: Callable[[], Any]) -> None:
        """Run an action without waiting forever: a button that opens a modal dialog may not return
        until the dialog closes, which is normal and not a failure."""
        problem: list[BaseException] = []

        def work() -> None:
            comtypes.CoInitializeEx(0)
            try:
                fn()
            except BaseException as e:  # handed to the caller below
                problem.append(e)

        before = set(self._hwnds())
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        end = time.monotonic() + self.action_timeout
        while thread.is_alive() and time.monotonic() < end:
            thread.join(0.05)
            if thread.is_alive() and set(self._hwnds()) - before:
                return
        if problem:
            e = problem[0]
            if isinstance(e, IronError):
                raise e
            raise IronError("ACTION_FAILED", f"The application rejected the action: {e}") from e
        if thread.is_alive():
            raise IronError("OUTCOME_UNKNOWN", f"The application did not answer within {self.action_timeout:.0f} s.")

    def _require_enabled(self, node: Node) -> None:
        if not node.ref.CurrentIsEnabled:
            raise IronError("ELEMENT_NOT_READY", f"'{clean(node.name)}' is disabled right now.")

    def invoke(self, node: Node) -> None:
        self._require_enabled(node)
        hwnd = node.ref.CachedNativeWindowHandle
        if hwnd and node.role == "Button" and "button" in node.class_name.lower():
            # Post the click. Invoke() stays inside the application until a dialog it opens is closed,
            # and every other automation call to that application times out in the meantime.
            control_id = user32.GetDlgCtrlID(ctypes.c_void_p(hwnd)) & 0xFFFF
            parent = user32.GetParent(ctypes.c_void_p(hwnd))
            user32.PostMessageW(ctypes.c_void_p(parent), 0x0111, control_id, ctypes.c_void_p(hwnd))
            return
        if "invoke" in node.patterns:
            self._act(lambda: self._pattern(node, "invoke").Invoke())
        else:
            self._act(lambda: self._pattern(node, "legacy").DoDefaultAction())

    def focus(self, node: Node) -> None:
        """Many programs only take in a field's value when the focus moves on, so a write moves it as a person would."""
        try:
            self._act(node.ref.SetFocus)
        except IronError as e:
            if e.name == "OUTCOME_UNKNOWN":
                raise  # not every control takes the focus, but a program that stops answering is a problem

    def select(self, node: Node) -> None:
        self._require_enabled(node)
        if node.role == "TabItem" and self._switch_tab(node):
            return
        self._act(lambda: self._pattern(node, "select").Select())

    def _switch_tab(self, node: Node) -> bool:
        """Windows' own tab strip can be asked to switch. Selecting a tab without the focus moves the strip only,
        and leaves the old page showing."""
        strip = self._node(self._uia.ControlViewWalker.GetParentElementBuildCache(node.ref, self._level))
        if "systabcontrol32" not in strip.class_name.lower() or not strip.handle:
            return False
        hwnd = ctypes.c_void_p(strip.handle)
        if user32.GetWindowLongW(hwnd, -16) & 0x100:  # TCS_BUTTONS: here the message would move the focus only
            _post_click(strip.handle, node.rect)
            return True
        tabs = [e for e in _elements(strip.ref.GetCachedChildren()) if ROLES.get(e.CachedControlType) == "TabItem"]
        index = next(i for i, e in enumerate(tabs) if self._uia.CompareElements(e, node.ref))
        self._act(lambda: user32.SendMessageW(hwnd, 0x1330, index, 0))  # TCM_SETCURFOCUS
        return True

    def get_value(self, node: Node) -> Any:
        if node.password:
            raise IronError("ACTION_FAILED", "Password fields are never read.")
        if "toggle" in node.patterns:
            state = self._pattern(node, "toggle").CurrentToggleState
            return None if state == U.ToggleState_Indeterminate else state == U.ToggleState_On
        if "value" in node.patterns:
            text = self._pattern(node, "value").CurrentValue or ""
            # A rich edit box always ends its text with a paragraph mark that nobody typed.
            return text.removesuffix("\r") if "richedit" in node.class_name.lower() else text
        if "range" in node.patterns:
            return self._pattern(node, "range").CurrentValue
        if "selection" in node.patterns:
            chosen = self._pattern(node, "selection").GetCurrentSelection()
            return chosen.GetElement(0).CurrentName if chosen.Length else ""
        if "select" in node.patterns:
            return bool(self._pattern(node, "select").CurrentIsSelected)
        raise IronError("ACTION_FAILED", f"'{node.name}' has no readable value.")

    def set_value(self, node: Node, value: Any) -> None:
        if node.password:
            raise IronError("ACTION_FAILED", "Password fields are never written.")
        self._require_enabled(node)
        self.focus(node)
        if node.role == "ComboBox":
            self._choose(node, str(value))
        elif "toggle" in node.patterns:
            for _ in range(3):  # a three-state box can need two steps
                if self.get_value(node) == bool(value):
                    return
                self._act(lambda: self._pattern(node, "toggle").Toggle())
        elif "value" in node.patterns:
            if self._pattern(node, "value").CurrentIsReadOnly:
                raise IronError("ELEMENT_NOT_READY", f"'{clean(node.name)}' is read-only right now.")
            self._act(lambda: self._pattern(node, "value").SetValue(str(value)))
        elif "range" in node.patterns:
            self._act(lambda: self._pattern(node, "range").SetValue(float(value)))
        elif "select" in node.patterns and value:
            self.select(node)
        else:
            raise IronError("ACTION_FAILED", f"'{node.name}' cannot be set.")

    def _expanded(self, node: Node) -> list[Node]:
        self._act(lambda: self._pattern(node, "expand").Expand())
        return poll(lambda: [n for n in self.tree(node).walk() if n.role == "ListItem"], 2.0) or []

    def _collapse(self, node: Node) -> None:
        self._act(lambda: self._pattern(node, "expand").Collapse())

    def _native_combo(self, node: Node) -> int:
        """The handle of a classic combo box. These answer CB_ messages even when UI Automation
        gives no way to open the list, which is the case for WinForms."""
        hwnd = node.ref.CachedNativeWindowHandle
        return hwnd if hwnd and "combobox" in node.class_name.lower() else 0

    def _choose(self, node: Node, value: str) -> None:
        hwnd = self._native_combo(node)
        if hwnd:
            texts = _combo_items(hwnd)
            if value in texts:
                user32.SendMessageW(ctypes.c_void_p(hwnd), 0x014E, texts.index(value), 0)  # CB_SETCURSEL
                # CB_SETCURSEL does not tell the application; send the notice a person's choice would send.
                control_id = user32.GetDlgCtrlID(ctypes.c_void_p(hwnd)) & 0xFFFF
                parent = ctypes.c_void_p(user32.GetParent(ctypes.c_void_p(hwnd)))
                self._act(lambda: user32.SendMessageW(parent, 0x0111, control_id | (1 << 16), ctypes.c_void_p(hwnd)))
                return
        elif "expand" in node.patterns:
            item = next((n for n in self._expanded(node) if n.name == value), None)
            if item is not None:
                self.select(item)
                self._collapse(node)
                return
            self._collapse(node)
        if self._editable(node) and "value" in node.patterns:
            self._act(lambda: self._pattern(node, "value").SetValue(value))
            return
        raise IronError("ACTION_FAILED", f"'{value}' is not in the list.")

    def _editable(self, node: Node) -> bool:
        hwnd = self._native_combo(node)
        if hwnd:
            return user32.GetWindowLongW(ctypes.c_void_p(hwnd), -16) & 3 != 3  # not CBS_DROPDOWNLIST
        return any(n.role == "Edit" for n in node.children)

    def options(self, node: Node) -> list[str]:
        """Choices of a fixed drop-down. An editable one may list client data, so it is not read."""
        if node.role != "ComboBox" or self._editable(node):
            return []
        hwnd = self._native_combo(node)
        if hwnd:
            return _combo_items(hwnd)
        if "expand" not in node.patterns:
            return []
        items = [n.name for n in self._expanded(node)]
        self._collapse(node)
        return items

    def columns(self, node: Node) -> list[str]:
        if "table" in node.patterns:
            found = [e.CurrentName for e in _elements(self._pattern(node, "table").GetCurrentColumnHeaders())]
            if any(found):
                return [n for n in found if n]
        for child in _elements(node.ref.BuildUpdatedCache(self._level).GetCachedChildren()):
            role = ROLES.get(child.CachedControlType)
            if role == "Header" or (role == "Custom" and node.role == "Table"):
                cells = [self._node(c) for c in _elements(child.BuildUpdatedCache(self._level).GetCachedChildren())]
                # WinForms: the first row holds the headers, after a corner cell that has no value.
                return [c.name for c in cells if c.name and (c.role == "HeaderItem" or "value" in c.patterns)]
        return []

    def rows(self, node: Node, limit: int, offset: int) -> tuple[list[list[str]], int]:
        if "grid" in node.patterns:
            grid = self._pattern(node, "grid")
            total, width = grid.CurrentRowCount, grid.CurrentColumnCount
            page = range(offset, min(offset + limit, total))
            return [[self._text(grid.GetItem(r, c)) for c in range(width)] for r in page], total
        if node.role == "Tree":
            names = [n.name for c in self._children(node) for n in self._read(c.ref).walk() if n.role == "TreeItem"]
            return [[n] for n in names[offset : offset + limit]], len(names)
        if node.role == "Table":  # the WinForms data grid

            def cells(row: Node) -> list[str]:
                return [self._text(c.ref) for c in self._children(row) if c.role == "DataItem"]

            lines = [c for c in self._children(node) if c.role == "Custom"]
            if lines and not cells(lines[0]):
                del lines[0]  # the headers
            if lines and not any(cells(lines[-1])):
                del lines[-1]  # the blank line for typing a new row
            return [cells(r) for r in lines[offset : offset + limit]], len(lines)
        if "items" in node.patterns:  # a list that makes its rows only as they scroll into view
            found, item = [], None
            container = self._pattern(node, "items")
            while item := container.FindItemByProperty(item, 0, None):
                found.append(item)
            return [[self._text(i)] for i in found[offset : offset + limit]], len(found)
        items = [c for c in self._children(node) if c.role in ROW_ROLES]
        out = []
        for item in items[offset : offset + limit]:
            cells = [
                self._text(c.ref) for c in self._children(item) if c.role in {"Text", "Edit", "Custom", "DataItem"}
            ]
            out.append(cells or [item.name])
        return out, len(items)

    def _children(self, node: Node) -> list[Node]:
        return [self._node(c) for c in _elements(node.ref.BuildUpdatedCache(self._level).GetCachedChildren())]

    def _text(self, el: Any) -> str:
        """What a cell shows. Its name can be its position ("Amount Row 3"), so its value comes first."""
        if not el:
            return ""
        node = self._node(el.BuildUpdatedCache(self._shallow))
        text = (self._pattern(node, "value").CurrentValue if "value" in node.patterns else node.name) or ""
        return "" if text == "(null)" else text

    def close_window(self, window: Node) -> None:
        user32.PostMessageW(ctypes.c_void_p(window.handle), 0x0010, 0, 0)  # WM_CLOSE, the same as Cancel

    # ---- pixels, used only by vision mode ----------------------------------------------------------------

    def capture(self, window: Node) -> Any:
        import win32gui
        import win32ui
        from PIL import Image

        hwnd = window.ref.CurrentNativeWindowHandle
        _, _, w, h = _hwnd_rect(hwnd)
        source = win32gui.GetWindowDC(hwnd)
        dc = win32ui.CreateDCFromHandle(source)
        memory = dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        try:
            bitmap.CreateCompatibleBitmap(dc, w, h)
            memory.SelectObject(bitmap)
            user32.PrintWindow(ctypes.c_void_p(hwnd), ctypes.c_void_p(memory.GetSafeHdc()), 2)
            return Image.frombuffer("RGB", (w, h), bitmap.GetBitmapBits(True), "raw", "BGRX", 0, 1)
        finally:
            win32gui.DeleteObject(bitmap.GetHandle())
            memory.DeleteDC()
            dc.DeleteDC()
            win32gui.ReleaseDC(hwnd, source)

    def click_at(self, window: Node, fx: float, fy: float) -> None:
        hwnd = window.ref.CurrentNativeWindowHandle
        user32.SetForegroundWindow(ctypes.c_void_p(hwnd))
        if not poll(lambda: user32.GetForegroundWindow() == hwnd, 1.0):
            raise IronError("ACTION_FAILED", f"Windows would not bring '{window.name}' to the front.")
        x, y, w, h = _hwnd_rect(hwnd)
        px, py = int(x + fx * w), int(y + fy * h)
        user32.SetCursorPos(px, py)
        pid = ctypes.c_ulong()
        under = user32.WindowFromPoint(ctypes.wintypes.POINT(px, py))
        user32.GetWindowThreadProcessId(ctypes.c_void_p(under), ctypes.byref(pid))
        if pid.value != self.pid:
            raise IronError("ACTION_FAILED", "Another program covers that point; nothing was clicked.")
        user32.mouse_event(0x0002, 0, 0, 0, 0)  # left button down, then up
        user32.mouse_event(0x0004, 0, 0, 0, 0)


def _elements(array: Any) -> list[Any]:
    return [array.GetElement(i) for i in range(array.Length)] if array else []


def _hwnd_rect(hwnd: int) -> tuple[int, int, int, int]:
    r = ctypes.wintypes.RECT()
    user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def _post_click(hwnd: int, rect: tuple[int, int, int, int]) -> None:
    if not hwnd:
        raise IronError("ACTION_FAILED", "The menu closed before it could be used.")
    point = ctypes.wintypes.POINT(rect[0] + rect[2] // 2, rect[1] + rect[3] // 2)
    user32.ScreenToClient(ctypes.c_void_p(hwnd), ctypes.byref(point))
    where = (point.y << 16) | (point.x & 0xFFFF)
    for message, buttons in ((0x0200, 0), (0x0201, 1), (0x0202, 0)):  # move, button down, button up
        user32.PostMessageW(ctypes.c_void_p(hwnd), message, buttons, where)


def _menu_items(menu: int) -> list[tuple[str, int, int, bool]]:
    handle = ctypes.c_void_p(menu)
    items = []
    for i in range(user32.GetMenuItemCount(handle)):
        buffer = ctypes.create_unicode_buffer(256)
        user32.GetMenuStringW(handle, i, buffer, 256, 0x400)  # by position
        state = user32.GetMenuState(handle, i, 0x400)
        sub = user32.GetSubMenu(handle, i)
        items.append((buffer.value, user32.GetMenuItemID(handle, i) & 0xFFFF, sub or 0, not state & 0x3))
    return items


def _combo_items(hwnd: int, limit: int = 500) -> list[str]:
    handle = ctypes.c_void_p(hwnd)
    texts = []
    for i in range(min(user32.SendMessageW(handle, 0x0146, 0, 0), limit)):  # CB_GETCOUNT
        size = user32.SendMessageW(handle, 0x0149, i, 0)  # CB_GETLBTEXTLEN
        buffer = ctypes.create_unicode_buffer(max(size, 0) + 1)
        user32.SendMessageW(handle, 0x0148, i, buffer)  # CB_GETLBTEXT
        texts.append(buffer.value)
    return texts


def _top_items(node: Node) -> list[Node]:
    if node.role == "MenuItem":
        return [node]
    return [n for c in node.children for n in _top_items(c)]


def stable_class(name: str) -> str:
    """WinForms and MFC add a per-process suffix to class names; keep the part that does not change."""
    parts = name.split(".")
    if name.startswith("WindowsForms") and len(parts) > 1:
        return ".".join(parts[:2])
    return "Afx" if name.startswith("Afx:") else name
