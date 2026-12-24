"""Turn a map of screens into capabilities: the things a person does there, each with a JSON Schema."""

from __future__ import annotations

from ..identify import COMMAND_ROLES, FIELD_ROLES, TABLE_ROLES, slug, unique
from ..models import AppModel, Capability, Contract, Discovery, Element, Risk, Screen, SdkFinding, SdkMember, Step
from ..safety import DISMISS, classify, needs_approval, opens_dialog

_CONFIRM = {"ok", "yes", "apply", "finish", "done"}
_JSON = {
    "integer": {"type": "integer"},
    "number": {"type": "number"},
    "string": {"type": "string"},
    "boolean": {"type": "boolean"},
    "date": {"type": "string", "format": "date-time"},
    "any": {},
    "array": {"type": "array"},
}
DRY_RUN = {
    "type": "boolean",
    "default": True,
    "description": "True (the default) checks everything and reports the plan without changing the application. "
    "Pass false to do it.",
}


EXPECTED_WINDOW = {
    "type": "string",
    "description": "Needed when dry_run is false: the `window` that the dry run returned, once you have checked it is "
    "the right client or file. If another one is open by then, nothing is changed.",
}
SWITCHES = {"dry_run": DRY_RUN, "expected_window": EXPECTED_WINDOW}  # inputs that are not fields of the program


def build_contract(model: AppModel, discovery: Discovery | None = None) -> Contract:
    contract = Contract(app=model.app, model=model, discovery=discovery)
    caps: list[Capability] = []
    for screen in model.screens:
        caps += _screen_capabilities(model, screen)
    if discovery:
        caps += _com_capabilities(discovery)
    contract.capabilities = _unique(caps)
    return contract


def _unique(caps: list[Capability]) -> list[Capability]:
    seen: set[str] = set()
    for cap in caps:
        cap.id = unique(cap.id[:60], seen)
        seen.add(cap.id)
    return caps


def field_schema(e: Element, write: bool = False) -> dict:
    schema: dict
    if e.role == "RadioButton" and write:
        schema = {"enum": [True]}  # it is cleared by choosing another one
    elif e.role in {"CheckBox", "RadioButton"}:
        schema = {"type": "boolean"} if write else {"type": ["boolean", "null"]}  # null: a third, in-between state
    elif e.role in {"Spinner", "Slider"} and "range" in e.patterns:
        schema = {"type": "number"}
    else:
        schema = {"type": "string"}
        if e.options:
            schema["enum"] = e.options
    return {**schema, "description": e.label or e.param}


def _inputs(fields: list[Element], write: bool) -> dict:
    props = {e.param: field_schema(e, write) for e in fields}
    if write:
        props |= SWITCHES
    return {"type": "object", "properties": props, "additionalProperties": False}


def _shown(**props: dict) -> dict:
    """What a tool that reads the screen returns, with the window it came from."""
    return _result(window={"type": "string"}, **props)


def _result(**props: dict) -> dict:
    return {"type": "object", "properties": {"success": {"const": True}, **props}, "required": ["success", *props]}


def _screen_capabilities(model: AppModel, screen: Screen) -> list[Capability]:
    name = slug(screen.title) if screen.kind == "main" else screen.id
    where = f"the '{screen.title}' {'window' if screen.kind != 'tab' else 'tab'} of {model.app.name}"
    fields = [e for e in screen.elements if e.role in FIELD_ROLES and not e.password]
    writable = [e for e in fields if not e.read_only]
    tables = [e for e in screen.elements if e.role in TABLE_ROLES]
    caps: list[Capability] = []
    if fields:
        caps.append(
            Capability(
                id=f"read_{name}",
                title=f"Read {screen.title}",
                kind="read",
                risk=Risk.READ,
                screen=screen.id,
                anchor=screen.id,
                description=f"Read the {len(fields)} field(s) on {where}.",
                steps=[Step(op="read", element=e.key, param=e.param) for e in fields],
                input_schema=_inputs([], False),
                output_schema=_shown(
                    fields={"type": "object", "properties": {e.param: field_schema(e) for e in fields}}
                ),
            )
        )
    if writable and screen.kind != "dialog":  # closing a dialog throws away what was typed
        caps.append(
            Capability(
                id=f"fill_{name}",
                title=f"Fill in {screen.title}",
                kind="fill",
                risk=Risk.WRITE,
                screen=screen.id,
                anchor=screen.id,
                input_schema=_inputs(writable, True),
                description=f"Type into fields on {where} without saving. Each value is read back to confirm it.",
                steps=[Step(op="set", element=e.key, param=e.param) for e in writable],
            )
        )
    for t in tables:
        label = slug(t.label) or name if len(tables) == 1 else slug(t.label) or t.key.split(":")[-1]
        columns = ", ".join(t.columns)
        caps.append(
            Capability(
                id=f"list_{label}",
                title=f"List {t.label or screen.title}",
                kind="table",
                risk=Risk.READ,
                screen=screen.id,
                anchor=t.key,
                description=f"Read rows from {where}." + (f" Columns: {columns}." if columns else ""),
                steps=[Step(op="read_table", element=t.key)],
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
                        "offset": {"type": "integer", "minimum": 0, "default": 0},
                    },
                },
                output_schema=_shown(rows={"type": "array"}, total={"type": "integer"}, has_more={"type": "boolean"}),
            )
        )
    openers = {s.entry[-1].element for s in model.screens if s.kind == "dialog"}
    for e in screen.elements:
        if e.role not in COMMAND_ROLES or e.key in openers:
            continue
        words = slug(e.label)
        if not words or (screen.kind == "dialog" and words in DISMISS):
            continue
        acts_on_form = e.risk in {Risk.WRITE, Risk.EXTERNAL, Risk.UNKNOWN} or words in _CONFIRM
        if e.role == "Button" and not e.looks and writable and acts_on_form:
            caps.append(
                Capability(
                    id=f"{name}_{words}",
                    title=f"{e.label}: {screen.title}",
                    kind="submit",
                    risk=e.risk,
                    screen=screen.id,
                    anchor=e.key,
                    input_schema=_inputs(writable, True),
                    description=f"Fill in the given fields on {where}, confirm each one, then press '{e.label}'. "
                    "Fields you leave out keep what is on the screen.",
                    steps=[
                        *(Step(op="set", element=f.key, param=f.param) for f in writable),
                        Step(op="invoke", element=e.key),
                    ],
                )
            )
            continue
        path = [*e.container, e.label] if e.role == "MenuItem" else [screen.title, e.label]
        if e.looks and screen.kind == "dialog":
            continue
        views = [s.element.split(":")[-1] for s in screen.entry if s.op == "invoke"]
        note = f" It first clicks {' and '.join(views)}." if views else ""
        note += " It asks for more information, which this tool does not supply." if opens_dialog(e.name) else ""
        caps.append(
            Capability(
                id="_".join(slug(p) for p in path),
                title=" > ".join(path),
                kind="command",
                backend="vision" if e.looks else "ui",
                risk=e.risk,
                screen=screen.id,
                anchor=e.key,
                description=f"Press '{' > '.join(path)}' in {model.app.name}. Risk: {e.risk}.{note}",
                steps=[Step(op="invoke", element=e.key)],
                input_schema=_inputs([], True),
            )
        )
    return caps


def _com_capabilities(d: Discovery, per_class: int = 150) -> list[Capability]:
    libraries = {f.path: f for f in d.findings if f.kind == "typelib"}
    caps: list[Capability] = []
    for f in d.findings:
        progid, library = f.details.get("progid"), libraries.get(f.details.get("typelib_path", ""))
        if f.kind != "com" or not progid or not library:
            continue
        coclass = next(
            (c for c in library.details["classes"].values() if c["clsid"].lower() == f.details["clsid"].lower()), None
        )
        if not coclass:
            continue
        members = [m for m in library.members if m.interface == coclass["interface"]]
        caps += [_com_capability(f, progid, m) for m in members[:per_class] if _callable(m)]
    return caps


def _callable(m: SdkMember) -> bool:
    """Plain values only: an object or an out parameter cannot come from a JSON caller."""
    return m.kind != "put" and not any(p.out or (p.type not in _JSON and not p.optional) for p in m.params)


def _com_capability(f: SdkFinding, progid: str, m: SdkMember) -> Capability:
    params = [p for p in m.params if p.type in _JSON]
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {**{p.name: _JSON[p.type] for p in params}, "dry_run": DRY_RUN},
        "required": [p.name for p in params if not p.optional],
    }
    short = progid.split(".")[0] if progid.count(".") > 1 else progid
    risk = Risk.READ if m.kind == "get" else classify(slug(m.name).replace("_", " "))
    return Capability(
        id=f"com_{slug(short)}_{slug(m.name)}",
        title=f"{progid}.{m.name}",
        kind="com",
        backend="com",
        risk=risk,
        anchor=f"{progid}.{m.name}",
        input_schema=schema,
        output_schema=_result(result={}),
        description=(m.doc or f"Call {m.name} on the COM class {progid}.") + " Needs the operator's approval.",
        steps=[Step(op="com_call")],
        com={
            "progid": progid,
            "member": m.name,
            "kind": m.kind,
            "params": [p.name for p in m.params],
            "server": f.path,
            "sha256": f.details.get("sha256", ""),
        },
    )


def approval_needed(cap: Capability) -> bool:
    """SDK members and controls found by sight always need approval: neither has proven what it does."""
    return cap.backend != "ui" or needs_approval(cap.risk)


def is_read(cap: Capability) -> bool:
    return cap.kind in {"read", "table"}
