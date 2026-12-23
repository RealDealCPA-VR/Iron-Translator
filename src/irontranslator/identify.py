"""Turn a live tree into addressable controls, and find a mapped control in a live tree.

`resolve` is exact on purpose. If a control moved or was renamed it raises, and `iron drift`
does the fuzzy matching where a person can review it."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .drivers.base import Node
from .errors import IronError
from .models import Element
from .safety import clean

FIELD_ROLES = {"Edit", "Document", "ComboBox", "CheckBox", "RadioButton", "Spinner", "Slider"}
COMMAND_ROLES = {"Button", "SplitButton", "Hyperlink", "MenuItem"}
TABLE_ROLES = {"DataGrid", "Table", "Tree", "List"}
CONTAINER_ROLES = {"Pane", "Group", "Window", "Custom", "Tab"}
MAPPED_ROLES = FIELD_ROLES | COMMAND_ROLES | TABLE_ROLES | {"TabItem"}
_SKIP = {"TitleBar", "ScrollBar", "MenuBar", "Menu", "StatusBar", "Header", "Thumb", "ToolTip"}
_LEAF = FIELD_ROLES | COMMAND_ROLES | TABLE_ROLES


@dataclass
class Flat:
    node: Node
    container: list[str] = field(default_factory=list)
    label: str = ""
    index: int = 0
    siblings: int = 1
    facts: dict | None = None  # what the explorer read from the control while it was on screen

    @property
    def signature(self) -> tuple:
        n = self.node
        return n.role, n.automation_id or n.name, tuple(self.container), self.index


def slug(text: str) -> str:
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text)
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def flatten(root: Node) -> list[Flat]:
    flats: list[Flat] = []
    texts: list[Node] = []

    def visit(node: Node, container: list[str], top: bool) -> None:
        if node.role in _SKIP:
            return
        if node.role == "Text":
            texts.append(node)
            return
        if node.role in MAPPED_ROLES:
            flats.append(Flat(node, container))
        if node.role in _LEAF:
            return  # what is inside a table is the user's data; what is inside a field is plumbing
        name = node.automation_id or node.name
        inner = [*container, name] if node.role in CONTAINER_ROLES and name and not top else container
        for child in node.children:
            visit(child, inner, False)

    visit(root, [], True)
    groups: dict[tuple, list[Flat]] = {}
    for f in flats:
        f.label = clean(f.node.name) or _nearby_label(f.node, texts)
        groups.setdefault((f.node.role, f.node.name, tuple(f.container)), []).append(f)
    for group in groups.values():
        for i, f in enumerate(group):
            f.index, f.siblings = i, len(group)
    return flats


def _nearby_label(node: Node, texts: list[Node]) -> str:
    """The text just left of a control, or just above it: how people read a form."""
    if node.role not in FIELD_ROLES | TABLE_ROLES:
        return ""
    x, y, w, h = node.rect
    best, best_distance = "", 220
    for t in texts:
        tx, ty, tw, th = t.rect
        if not t.name.strip():
            continue
        if abs((ty + th / 2) - (y + h / 2)) < 12 and tx + tw <= x + 4:
            distance = x - (tx + tw)
        elif ty + th <= y + 4 and abs(tx - x) < 30 and y - (ty + th) < 30:
            distance = y - (ty + th) + 5
        else:
            continue
        if distance < best_distance:
            best, best_distance = clean(t.name), distance
    return best


def resolve(element: Element, root: Node) -> Node:
    same_role = [f for f in flatten(root) if f.node.role == element.role]
    if element.automation_id:
        found = [f for f in same_role if f.node.automation_id == element.automation_id]
        if element.automation_id.isdigit() and element.name:
            # Win32 control numbers get reused between releases, so the wording must agree too.
            found = [f for f in found if clean(f.node.name) == clean(element.name)]
        if len(found) > 1:
            found = [f for f in found if f.container == element.container] or found
    else:
        found = [f for f in same_role if f.node.name == element.name and f.container == element.container]
        if len(found) > 1 and len(found) == element.siblings:
            found = [f for f in found if f.index == element.index]
    where = {"element": element.key, "label": element.label}
    if not found:
        raise IronError("ELEMENT_NOT_FOUND", f"'{element.label or element.key}' is not on the screen.", **where)
    if len(found) > 1:
        raise IronError("ELEMENT_AMBIGUOUS", f"{len(found)} controls match '{element.label or element.key}'.", **where)
    return found[0].node


def buttons(window: Node) -> list[Node]:
    return [f.node for f in flatten(window) if f.node.role == "Button"]


def texts(window: Node) -> list[str]:
    out: list[str] = []

    def visit(n: Node) -> None:
        if n.role in {"TitleBar", "MenuBar"} | TABLE_ROLES:
            return
        if n.role == "Text" and n.name.strip():
            out.append(n.name.strip())
        for c in n.children:
            visit(c)

    visit(window)
    return out


def status_text(window: Node) -> str:
    bars = [n for n in window.children if n.role == "StatusBar"]
    return " | ".join(t.name for b in bars for t in b.walk() if t.role == "Text" and t.name.strip())
