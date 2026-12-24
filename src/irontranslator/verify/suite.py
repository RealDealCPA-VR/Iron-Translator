"""Prove an adapter against the real application, and switch off whatever fails."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

import jsonschema
from pydantic import Field

from ..drivers.base import Driver, Node
from ..errors import IronError
from ..identify import resolve
from ..mapping.build import SWITCHES, approval_needed, is_read
from ..models import Capability, Contract, Element, Model, Policy, Screen, now
from ..runtime.engine import Engine
from ..runtime.navigate import Navigator

Kind = Literal["contract", "gate", "locate", "read", "dry_run", "round_trip"]
_REASON = "failed verification: "


class Check(Model):
    id: str
    kind: Kind
    target: str
    status: Literal["pass", "fail", "skip"] = "skip"
    detail: str = ""
    missing: list[str] = Field(default=[], description="Controls that were not found on a screen that was reached")


class Report(Model):
    app: str
    version: str
    revision: int
    ran_at: str = Field(default_factory=now)
    wrote_to_app: bool = False
    checks: list[Check] = []

    @property
    def ok(self) -> bool:
        return not any(c.status == "fail" for c in self.checks)

    def counts(self) -> dict[str, int]:
        return {s: sum(c.status == s for c in self.checks) for s in ("pass", "fail", "skip")}

    def markdown(self) -> str:
        n = self.counts()
        lines = [
            f"# Verification: {self.app} {self.version} (contract r{self.revision})",
            "",
            f"{n['pass']} passed, {n['fail']} failed, {n['skip']} skipped. Run at {self.ran_at}. "
            f"{'Fields were written and restored.' if self.wrote_to_app else 'Nothing was written.'}",
            "",
            "| Check | Target | Result | Detail |",
            "|---|---|---|---|",
        ]
        lines += [f"| {c.kind} | `{c.target}` | {c.status} | {c.detail} |" for c in self.checks]
        return "\n".join(lines) + "\n"


def verify(
    contract: Contract,
    connect: Callable[..., Driver],
    allow_writes: bool = False,
    live: bool = True,
    settle: float = 2.0,
    blocked: list[str] | None = None,
) -> Report:
    """`blocked`: tools the operator has blocked. They are left alone here too."""
    report = Report(
        app=contract.app.name,
        version=contract.app.version,
        revision=contract.revision,
        wrote_to_app=allow_writes and live,
    )

    def run(kind: Kind, target: str, fn: Callable[[], str | None]) -> None:
        check = Check(id=f"{kind}:{target}", kind=kind, target=target)
        try:
            detail = fn() or ""
            check.status, check.detail = ("skip", detail[5:]) if detail.startswith("skip:") else ("pass", detail)
        except IronError as e:
            check.status, check.detail = "fail", _why(e.name, e.context)
            check.missing = e.context.get("missing", [])
        except AssertionError as e:
            check.status, check.detail = "fail", str(e)
        except jsonschema.ValidationError as e:
            where = ".".join(map(str, e.absolute_schema_path))
            check.status, check.detail = "fail", f"The result does not fit its schema at {where}."
        report.checks.append(check)

    run("contract", "contract", lambda: _check_contract(contract))
    for cap in contract.capabilities:
        if not is_read(cap):
            run("gate", cap.id, lambda c=cap: _check_gate(contract, c))
    if not live:
        return report

    driver = connect(contract, Policy())
    contract = contract.model_copy(deep=True)
    for cap in contract.capabilities:
        if cap.disabled_reason.startswith(_REASON):
            cap.enabled = True  # give a tool that failed before the chance to pass
    off = blocked or []
    engine = Engine(contract, Policy(blocked=off), connect=lambda *_: driver, settle=settle)
    writer = Engine(contract, Policy(mode="read_write", blocked=off), connect=lambda *_: driver, settle=settle)
    for screen in contract.model.screens:
        run("locate", screen.id, lambda s=screen: _check_locate(contract, driver, s, settle))
    for cap in contract.capabilities:
        if cap.backend != "ui" or cap.id in off:
            continue
        if is_read(cap):
            run("read", cap.id, lambda c=cap: _check_read(engine, c))
        elif cap.kind in {"fill", "submit"} and not approval_needed(cap):
            run("dry_run", cap.id, lambda c=cap: _check_dry_run(contract, engine, c))
        if cap.kind == "fill" and allow_writes:
            run("round_trip", cap.id, lambda c=cap: _check_round_trip(contract, writer, c))
    return report


def _why(error: str, context: dict[str, Any]) -> str:
    """The code and the control. A message can quote a window's title, which can name a client."""
    return f"{error}: {context['element']}" if context.get("element") else error


def _check_contract(contract: Contract) -> None:
    ids = [c.id for c in contract.capabilities]
    assert len(ids) == len(set(ids)), "Two tools share a name."
    elements = contract.model.elements()
    for cap in contract.capabilities:
        jsonschema.Draft202012Validator.check_schema(cap.input_schema)
        missing = [s.element for s in cap.steps if s.element and s.element not in elements]
        assert not missing, f"{cap.id} refers to controls that are not mapped: {missing}"
        assert not any(elements[s.element].password for s in cap.steps if s.element), f"{cap.id} uses a password field."


def _check_gate(contract: Contract, cap: Capability) -> str:
    """In the default policy the call must be refused before anything connects to the application."""

    def forbidden(*_: Any) -> Driver:
        raise AssertionError("The call reached the application.")

    args = {
        k: _sample(v) for k, v in cap.input_schema["properties"].items() if k in cap.input_schema.get("required", [])
    }
    engine = Engine(
        contract.model_copy(update={"capabilities": [cap.model_copy(update={"enabled": True})]}),
        Policy(),
        connect=forbidden,
    )
    result = engine.call(cap.id, {**args, "dry_run": False})
    expected = "NOT_APPROVED" if approval_needed(cap) else "READ_ONLY"
    assert result.get("error") == expected, f"Expected {expected}, got {result.get('error') or 'success'}."
    return f"refused with {expected}"


def _check_locate(contract: Contract, driver: Driver, screen: Screen, settle: float) -> str:
    if any(s.op == "invoke" for s in screen.entry):
        return "skip:reached by clicking a control known only by sight"
    nav = Navigator(driver, contract.model, settle)
    try:
        nav.go(screen.entry)
        mapped = [e for e in screen.elements if e.role != "MenuItem" and not e.looks]
        missing = []
        try:
            nav.find_all(mapped)
        except IronError:
            root = driver.tree(nav.window)
            missing = [e.key for e in mapped if not _is_there(e, root)]
        items = [e for e in screen.elements if e.role == "MenuItem"]
        for path in {tuple(e.container) for e in items}:
            try:
                names = {n.name for n in driver.menu(nav.stack[0], list(path))}
            except IronError:
                names = set()
            missing += [e.key for e in items if tuple(e.container) == path and e.name not in names]
        driver.close_menus(nav.stack[0])
    finally:
        nav.leave()
    if missing:
        raise IronError("ELEMENT_NOT_FOUND", "", element=", ".join(missing), missing=missing)
    return f"{len(mapped) + len(items)} control(s) found"


def _is_there(element: Element, root: Node) -> bool:
    try:
        return bool(resolve(element, root))
    except IronError:
        return False


def _check_read(engine: Engine, cap: Capability) -> str:
    result = engine.call(cap.id, {"limit": 5} if cap.kind == "table" else {})
    assert result["success"], _why(result.get("error", ""), result.get("context", {}))
    jsonschema.validate({**result, "fields": {}} if cap.kind == "read" else result, cap.output_schema)
    # Counts only: a report must not carry the application's data.
    return f"{result['total']} row(s)" if cap.kind == "table" else f"{len(result['fields'])} field(s)"


def _values(engine: Engine, contract: Contract, cap: Capability) -> dict[str, Any] | None:
    reader = next((c for c in contract.capabilities if c.kind == "read" and c.screen == cap.screen), None)
    if reader is None or reader.id in engine.policy.blocked:
        return None
    result = engine.call(reader.id)
    if not result["success"]:
        raise IronError(result["error"], result["message"], **result["context"])
    return result["fields"]


def _sample(schema: dict, current: Any = None) -> Any:
    if "enum" in schema:
        return next((v for v in schema["enum"] if v != current), schema["enum"][0])
    return {"boolean": not current, "integer": 1, "number": 1}.get(schema.get("type", "string"), "1")


def _check_dry_run(contract: Contract, engine: Engine, cap: Capability) -> str:
    before = _values(engine, contract, cap)
    if before is None:
        return "skip:no way to read the fields back"
    args = {k: _sample(v, before.get(k)) for k, v in cap.input_schema["properties"].items() if k not in SWITCHES}
    result = engine.call(cap.id, args)
    assert result["success"], _why(result.get("error", ""), result.get("context", {}))
    after = _values(engine, contract, cap)
    changed = [k for k in before if before[k] != after[k]]
    assert not changed, f"The dry run changed {changed}."
    return f"planned {len(result['plan'])} step(s), changed nothing"


def _write(engine: Engine, cap: Capability, args: dict[str, Any]) -> dict[str, Any]:
    planned = engine.call(cap.id, args)
    if not planned["success"]:
        return planned
    return engine.call(cap.id, {**args, "dry_run": False, "expected_window": planned["window"]})


def _check_round_trip(contract: Contract, engine: Engine, cap: Capability) -> str:
    original = _values(engine, contract, cap)
    if original is None:
        return "skip:no way to restore the fields"
    failed, picky = [], []
    try:
        for param, schema in cap.input_schema["properties"].items():
            if param not in SWITCHES and original[param] is not None:  # an in-between state could not be put back
                result = _write(engine, cap, {param: _sample(schema, original[param])})
                if result.get("error") == "READBACK_MISMATCH":
                    picky.append(param)  # it has a format of its own, and the runtime noticed: that is a pass
                elif not result["success"]:
                    failed.append(f"{param} ({result['error']})")
    finally:
        elements = contract.model.elements()
        restore = {
            s.param: original[s.param]
            for s in cap.steps
            if original[s.param] is not None
            and not (elements[s.element].options and original[s.param] not in elements[s.element].options)
        }
        for param, value in restore.items():  # one at a time, so one stubborn field does not strand the rest
            _write(engine, cap, {param: value})
    after = _values(engine, contract, cap)
    unrestored = [k for k in original if original[k] != after[k]]
    assert not unrestored, f"Could not restore {unrestored}. Check these fields in the application."
    assert not failed, f"Could not write: {', '.join(failed)}"
    note = f"; {', '.join(picky)} accept only certain formats" if picky else ""
    return f"{len(original)} field(s) written, read back and restored{note}"


def quarantine(contract: Contract, report: Report) -> list[str]:
    """Switch off tools whose checks failed, and switch back on those that now pass. Returns what is off."""
    failed: dict[str, str] = {}
    for c in report.checks:
        if c.status != "fail":
            continue
        for cap in contract.capabilities:
            if cap.id == c.target or (c.kind == "locate" and cap.screen == c.target and _affected(cap, c)):
                failed.setdefault(cap.id, f"{c.kind}: {c.detail}")
    ran = {(c.kind, c.target) for c in report.checks if c.status != "skip"}
    for cap in contract.capabilities:
        if cap.id in failed:
            cap.enabled, cap.disabled_reason = False, _REASON + failed[cap.id]
        elif cap.disabled_reason.startswith(_REASON):
            kind = cap.disabled_reason.removeprefix(_REASON).partition(":")[0]  # only the same check can clear it
            if {(kind, cap.id), (kind, cap.screen)} & ran:
                cap.enabled, cap.disabled_reason = True, ""
    return sorted(failed)


def _affected(cap: Capability, locate: Check) -> bool:
    """One missing button must not switch off the list beside it. A screen that was not reached takes all its tools."""
    return not locate.missing or any(s.element in locate.missing for s in cap.steps)
