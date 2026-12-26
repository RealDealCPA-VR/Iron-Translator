"""Run one capability safely. Order matters: arguments, policy, version, window state, then the action."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from datetime import datetime
from functools import cached_property
from pathlib import Path
from typing import Any

import jsonschema

from ..drivers.base import Driver, Node, poll
from ..errors import IronError
from ..identify import flatten, slug, status_text, texts
from ..mapping.build import approval_needed, is_read
from ..models import Capability, Contract, Policy, Risk, load, now
from ..safety import SIGN_IN
from . import grants
from .navigate import Navigator

NOT_DONE = (
    "Nothing was changed. If `window` is the right client or file, call again with dry_run false and expected_window "
    "set to it."
)


def windows_driver(contract: Contract, policy: Policy) -> Driver:
    from ..drivers.uia import UiaDriver

    try:
        return UiaDriver.attach(contract.app.exe)
    except IronError as e:
        if e.name != "APP_NOT_RUNNING":
            raise
        if policy.allow_launch:
            return UiaDriver.launch(contract.app.exe, policy.launch_args)
        return UiaDriver.attach(Path(contract.app.exe).name)  # an update may have moved the program


class Engine:
    def __init__(
        self,
        contract: Contract,
        policy: Policy | Path | None = None,
        audit: Path | None = None,
        connect: Callable[[Contract, Policy], Driver] = windows_driver,
        settle: float = 2.0,
    ):
        self.contract, self.audit_file, self.settle = contract, audit, settle
        self.patience = 30.0  # seconds a save may take before its outcome counts as unknown
        self._policy_source = policy or Policy()
        self._connect = connect
        self._driver: Driver | None = None
        self._com: dict[str, Any] = {}
        self._elements = contract.model.elements()

    # ---- policy ------------------------------------------------------------------------------------------

    @property
    def policy(self) -> Policy:
        if isinstance(self._policy_source, Policy):
            return self._policy_source
        # Read every time. Two quick saves can share a timestamp, and a revoked approval must never linger.
        return grants.limit(self._asked(), grants.read(self._policy_source.parent), self._digest)

    def _asked(self) -> Policy:
        source = self._policy_source
        return source if isinstance(source, Policy) else load(Policy, source)

    @cached_property
    def _digest(self) -> str:
        return grants.digest(self.contract)

    def _needs_approval(self, cap: Capability) -> bool:
        """Also when the way to its screen is a click on something known only by sight."""
        screen = self.contract.model.screen(cap.screen)
        return approval_needed(cap) or any(s.op == "invoke" for s in (screen.entry if screen else []))

    def visible(self) -> list[Capability]:
        """Tools worth showing a caller. Ones that need approval stay hidden until they have it."""
        p = self.policy
        return [
            c
            for c in self.contract.capabilities
            if c.enabled and c.id not in p.blocked and (not self._needs_approval(c) or c.id in p.approved)
        ]

    def _gate(self, cap: Capability, dry_run: bool) -> None:
        p = self.policy
        if not cap.enabled:
            raise IronError("BLOCKED", f"'{cap.id}' is switched off: {cap.disabled_reason}", tool=cap.id)
        if cap.id in p.blocked:
            raise IronError("BLOCKED", f"'{cap.id}' is blocked.", tool=cap.id)
        if self._needs_approval(cap) and cap.id not in p.approved:
            raise IronError("NOT_APPROVED", f"'{cap.id}' (risk: {cap.risk}) is not approved.", tool=cap.id)
        if not is_read(cap) and not dry_run and p.mode != "read_write":
            raise IronError("READ_ONLY", "This adapter is in read-only mode.", tool=cap.id)

    # ---- connection --------------------------------------------------------------------------------------

    def driver(self) -> Driver:
        if self._driver is None or not self._driver.alive():
            self._driver = self._connect(self.contract, self.policy)
        return self._driver

    def version_note(self, exe: str) -> str:
        """Empty when this program is the one that was mapped."""
        if not exe or not self.contract.app.sha256:
            return ""
        from ..discover.binary import identify, sha256

        if not Path(exe).is_file():
            return "The program's file has moved, so its version cannot be confirmed."
        if sha256(Path(exe)) == self.contract.app.sha256:
            return ""
        return (
            f"The application is now version {identify(Path(exe)).version or '?'}; "
            f"this adapter was made for {self.contract.app.version or '?'}."
        )

    def status(self) -> dict[str, Any]:
        try:
            shown = {c.id for c in self.visible()}
        except IronError as e:
            return e.to_dict()
        out: dict[str, Any] = {
            "success": True,
            "application": self.contract.app.name,
            "mapped_version": self.contract.app.version,
            "contract_revision": self.contract.revision,
            "mode": self.policy.mode,
            "tools": len(shown),
            "needs_approval": [
                {"tool": c.id, "risk": c.risk}
                for c in self.contract.capabilities
                if c.enabled and c.id not in shown and c.backend != "com"
            ],
            "sdk_tools_needing_approval": sum(
                c.id not in shown for c in self.contract.capabilities if c.backend == "com"
            ),
            "switched_off": [
                {"tool": c.id, "reason": c.disabled_reason} for c in self.contract.capabilities if not c.enabled
            ],
        }
        if self._asked().model_dump(exclude={"blocked"}) != self.policy.model_dump(exclude={"blocked"}):
            out["not_confirmed"] = "policy.json asks for more than a person has allowed. See `iron policy <workspace>`."
        try:
            self._driver = None  # look again: the program may have been restarted
            out["window"] = Navigator(self.driver(), self.contract.model, self.settle).title()
            out |= {"connected": True, "ready": True, "version_warning": self.version_note(self.driver().exe())}
        except IronError as e:
            out |= {"connected": e.name not in {"APP_NOT_RUNNING"}, "ready": False, "problem": e.to_dict()}
        return out

    # ---- execution ---------------------------------------------------------------------------------------

    def call(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Never raises: a failure comes back as a structured error."""
        started, args = time.monotonic(), dict(arguments or {})
        cap = self.contract.capability(name)
        dry_run = bool(args.pop("dry_run", True)) if cap and not is_read(cap) else False
        expected = args.pop("expected_window", None) if cap and cap.backend != "com" else None
        try:
            if cap is None:
                raise IronError("UNKNOWN_CAPABILITY", f"There is no tool '{name}'.")
            # Not every contract lists expected_window: those made before it existed do not. It is checked here.
            given = dict(arguments or {})
            if cap.backend != "com":
                given.pop("expected_window", None)
            self._validate(cap, given)
            if expected is not None and not isinstance(expected, str):
                raise IronError(
                    "INVALID_ARGUMENTS",
                    "Some arguments are not valid.",
                    problems=[{"field": "expected_window", "rule": "type", "expected": "string"}],
                )
            self._gate(cap, dry_run)
            if cap.backend == "com":
                result = self._com_call(cap, args, dry_run)
            else:
                result = self._ui_call(cap, args, dry_run, expected)
        except IronError as e:
            result = e.to_dict()
        except Exception as e:  # a dead window or a COM fault: report it, keep the server up
            self._driver = None
            result = IronError("BACKEND_ERROR", f"{type(e).__name__}: {e}").to_dict()
        self._audit(name, sorted(args), dry_run, result, time.monotonic() - started)
        return result

    def _validate(self, cap: Capability, arguments: dict[str, Any]) -> None:
        errors = sorted(jsonschema.Draft202012Validator(cap.input_schema).iter_errors(arguments), key=str)
        if errors:
            # Say which field is wrong, not what was in it: messages can end up in logs.
            where = [
                {
                    "field": ".".join(map(str, e.path)) or "(arguments)",
                    "rule": e.validator,
                    "expected": e.validator_value
                    if e.validator in {"type", "enum", "required", "maximum", "minimum"}
                    else "",
                }
                for e in errors
            ]
            raise IronError("INVALID_ARGUMENTS", "Some arguments are not valid.", problems=where)

    def _audit(self, tool: str, fields: list[str], dry_run: bool, result: dict, seconds: float) -> None:
        if not self.audit_file:
            return
        entry = {
            "at": now(),
            "tool": tool,
            "fields": fields,
            "dry_run": dry_run,
            "success": result["success"],
            "error": result.get("error", ""),
            "ms": round(seconds * 1000),
        }
        try:
            self.audit_file.parent.mkdir(parents=True, exist_ok=True)
            with self.audit_file.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError as e:  # the action is done; an error now would invite the caller to do it again
            result["audit_warning"] = f"This call could not be written to the audit log: {e.strerror}."

    def _ui_call(self, cap: Capability, args: dict[str, Any], dry_run: bool, expected: str | None) -> dict[str, Any]:
        driver = self.driver()
        warning = self.version_note(driver.exe())
        if not is_read(cap) and not dry_run:
            self._require_version(warning)
        nav = Navigator(driver, self.contract.model, self.settle)
        screen = self.contract.model.screen(cap.screen)
        result: dict[str, Any] = {"success": True}
        try:
            nav.go(screen.entry if screen else [], focus=not is_read(cap) and not dry_run)
            result["window"] = window = nav.title()
            if expected is not None and expected.strip() != window:
                raise IronError("WINDOW_NOT_CONFIRMED", f"'{window}' is open, not '{expected}'.", window=window)
            if expected is None and not is_read(cap) and not dry_run:
                raise IronError(
                    "WINDOW_NOT_CONFIRMED", f"'{window}' is open. Is that the one to change?", window=window
                )
            if cap.kind == "read":
                nodes = nav.find_all([self._elements[s.element] for s in cap.steps])
                result["fields"] = {s.param: driver.get_value(n) for s, n in zip(cap.steps, nodes, strict=True)}
            elif cap.kind == "table":
                result |= self._table(cap, args, nav, driver)
            elif dry_run:
                result |= self._plan(cap, args, nav, driver)
            else:
                result |= self._write(cap, args, nav, driver)
        finally:
            self._leave(nav)
        if warning:
            result["warning"] = warning
        return result

    def _require_version(self, warning: str) -> None:
        if warning and not self.policy.allow_version_mismatch:
            raise IronError("VERSION_CHANGED", warning)

    def _leave(self, nav: Navigator) -> None:
        """Close what we opened. If that fails, the next call reports the window that is in the way."""
        try:
            nav.leave()
        except Exception:
            self._driver = None

    def _table(self, cap: Capability, args: dict, nav: Navigator, driver: Driver) -> dict[str, Any]:
        element = self._elements[cap.steps[0].element]
        limit, offset = args.get("limit", 100), args.get("offset", 0)
        node = nav.find(element)
        rows, total = driver.rows(node, limit, offset)
        # The headings as they are now: a person can move columns, and an amount must not end up under another name.
        columns = driver.columns(node)
        named = len(set(columns)) == len(columns)
        shaped = [
            dict(zip(columns, r, strict=False)) if named and len(columns) >= len(r) else {"cells": r} for r in rows
        ]
        return {
            "columns": columns,
            "rows": shaped,
            "total": total,
            "offset": offset,
            "has_more": offset + len(rows) < total,
        }

    def _targets(self, cap: Capability, args: dict, nav: Navigator) -> list[tuple[str, Node, Any]]:
        steps = [s for s in cap.steps if s.op == "set" and s.param in args]
        nodes = nav.find_all([self._elements[s.element] for s in steps]) if steps else []
        return [(s.param, n, args[s.param]) for s, n in zip(steps, nodes, strict=True)]

    def _plan(self, cap: Capability, args: dict, nav: Navigator, driver: Driver) -> dict[str, Any]:
        plan = [{"set": p, "from": driver.get_value(n), "to": v} for p, n, v in self._targets(cap, args, nav)]
        for s in cap.steps:
            if s.op == "invoke":
                element = self._elements[s.element]
                if element.looks:
                    nav.look(element)
                elif element.role != "MenuItem":
                    nav.find(element)
                plan.append({"press": element.label})
        return {"dry_run": True, "plan": plan, "note": NOT_DONE}

    def _write(self, cap: Capability, args: dict, nav: Navigator, driver: Driver) -> dict[str, Any]:
        written = {}

        def check(param: str, node: Node, value: Any) -> Any:
            actual = driver.get_value(node)
            if actual != value and str(actual).strip() != str(value).strip():
                raise IronError(
                    "READBACK_MISMATCH",
                    f"'{param}' does not hold the value that was typed.",
                    field=param,
                    now=actual,
                )
            return actual

        known = {w.handle for w in driver.windows()}
        targets = self._targets(cap, args, nav)
        for param, node, value in targets:
            before = driver.get_value(node)
            driver.set_value(node, value)
            written[param] = {"from": before, "to": check(param, node, value)}
        out: dict[str, Any] = {"dry_run": False, "written": written}
        press = next((self._elements[s.element] for s in cap.steps if s.op == "invoke"), None)
        if press and press.role == "Button" and not press.looks:
            driver.focus(nav.find(press))
        # The program may correct, refuse or clear a field when the focus leaves it. Look again before pressing.
        if not driver.wait_idle(nav.window, self.patience):
            raise IronError("NOT_RESPONDING", "The application stopped answering. Nothing was pressed.")
        if any(w.handle not in known for w in driver.windows()):
            raise IronError(
                "ACTION_FAILED",
                "The application objected to a value. Nothing was pressed.",
                **self._aftermath(driver, nav, known),
            )
        for target in self._targets(cap, args, nav):  # setting one field can change another
            check(*target)
        if press:
            nav.press(press)
            out["pressed"] = press.label
            try:
                out |= self._aftermath(driver, nav, known)
            except Exception as e:  # the press cannot be taken back, so this must not read as "nothing happened"
                raise IronError(
                    "OUTCOME_UNKNOWN", f"'{press.label}' was pressed, but what followed could not be read: {e}"
                ) from e
            if out.get("application_closed") and cap.risk is not Risk.SESSION:
                raise IronError("OUTCOME_UNKNOWN", f"The application closed after '{press.label}' was pressed.", **out)
        return out

    def _aftermath(self, driver: Driver, nav: Navigator, known: set[int]) -> dict[str, Any]:
        """What the application did next. A message box is its answer, so pass the words on."""
        if driver.alive() and not driver.wait_idle(nav.stack[0], self.patience):
            raise IronError("OUTCOME_UNKNOWN", f"it was still busy after {self.patience:.0f} s.")
        if not driver.alive():
            return {"application_closed": True}
        found = poll(lambda: [w for w in driver.windows() if w.handle not in known], 0.6)
        messages = []
        for window in reversed(found):
            tree = driver.tree(window)
            message = {"title": window.name, "text": " ".join(texts(tree))}
            controls = [f.node for f in flatten(tree)]
            choices = [n for n in controls if n.role == "Button"]
            if SIGN_IN.search(window.name):
                message["left_open"] = "It asks for a sign-in, which a person must complete."
            elif len(controls) == len(choices) == 1 and slug(choices[0].name) in {"ok", "close"}:
                driver.invoke(choices[0])
                poll(lambda w=window: w.handle not in {x.handle for x in driver.windows()}, self.settle)
            else:
                message["left_open"] = f"A person should deal with it. Its buttons: {[b.name for b in choices]}"
            messages.append(message)
        out: dict[str, Any] = {}
        if messages:
            out = {
                "messages": messages,
                "note": "The application answered with a message. Read it: the action may have been refused.",
            }
        windows = driver.windows()
        if not windows:
            return out | {"application_closed": True}
        status = status_text(driver.tree(windows[0])) if windows[0].enabled else ""
        return out | ({"status_bar": status} if status else {})

    def _com_call(self, cap: Capability, args: dict, dry_run: bool) -> dict[str, Any]:
        spec = cap.com
        if dry_run:
            return {
                "success": True,
                "dry_run": True,
                "plan": [{"call": cap.title, "arguments": sorted(args)}],
                "note": "Nothing was called. Call again with dry_run false to do this.",
            }
        self._require_version(self.version_note(self.contract.app.exe) or _server_note(spec))
        import pythoncom
        import win32com.client

        try:
            target = self._com.get(spec["progid"]) or win32com.client.dynamic.Dispatch(spec["progid"])
            self._com[spec["progid"]] = target
            ole = target._oleobj_
            dispid = ole.GetIDsOfNames(spec["member"])
            types = cap.input_schema["properties"]
            given = [_native(args[p], types[p]) if p in args else pythoncom.Missing for p in spec["params"]]
            while given and given[-1] is pythoncom.Missing:
                given.pop()
            how = pythoncom.DISPATCH_PROPERTYGET if spec["kind"] == "get" else pythoncom.DISPATCH_METHOD
            value = ole.Invoke(dispid, 0, how, True, *given)
        except pythoncom.com_error as e:
            self._com.pop(spec["progid"], None)
            if e.hresult & 0xFFFFFFFF == 0x80040154:  # class not registered, for a program of this bitness
                bits = 64 if sys.maxsize > 2**32 else 32
                raise IronError("UNSUPPORTED", f"{spec['progid']} is not available to {bits}-bit Python.") from e
            detail = (e.excepinfo[2] if e.excepinfo else "") or e.strerror
            raise IronError("BACKEND_ERROR", f"{cap.title} failed: {detail}", hresult=e.hresult & 0xFFFFFFFF) from e
        return {"success": True, "dry_run": False, "result": _plain(value)}


def _server_note(spec: dict) -> str:
    """The class can live in a file of its own, with updates of its own."""
    from ..discover.binary import sha256

    path = Path(spec["server"])
    if not spec["sha256"] or (path.is_file() and sha256(path) == spec["sha256"]):
        return ""
    return f"{path.name}, which provides {spec['progid']}, is not the file this adapter was made for."


def _native(value: Any, schema: dict) -> Any:
    """COM reads a date in text the way the computer's region writes dates, so never hand it text."""
    if schema.get("format") != "date-time":
        return value
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise IronError("INVALID_ARGUMENTS", "A date must look like 2026-01-31 or 2026-01-31T09:30:00.") from None


def _plain(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, tuple | list):
        return [_plain(v) for v in value]
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return f"<{type(value).__name__}: an object, which cannot be returned as JSON>"
