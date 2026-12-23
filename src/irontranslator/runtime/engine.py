"""Run one capability safely. Order matters: arguments, policy, version, window state, then the action."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import jsonschema

from ..drivers.base import Driver, Node
from ..errors import IronError
from ..identify import buttons, status_text, texts
from ..mapping.build import approval_needed, is_read
from ..models import Capability, Contract, Element, Policy, load, now
from ..safety import SIGN_IN
from .navigate import Navigator


def windows_driver(contract: Contract, policy: Policy) -> Driver:
    from ..drivers.uia import UiaDriver

    try:
        return UiaDriver.attach(contract.app.exe)
    except IronError:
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
        return load(Policy, self._policy_source)

    def visible(self) -> list[Capability]:
        """Tools worth showing a caller. Ones that need approval stay hidden until they have it."""
        p = self.policy
        return [
            c
            for c in self.contract.capabilities
            if c.enabled and c.id not in p.blocked and (not approval_needed(c) or c.id in p.approved)
        ]

    def _gate(self, cap: Capability, dry_run: bool) -> None:
        p = self.policy
        if not cap.enabled:
            raise IronError("BLOCKED", f"'{cap.id}' is switched off: {cap.disabled_reason}", tool=cap.id)
        if cap.id in p.blocked:
            raise IronError("BLOCKED", f"'{cap.id}' is blocked.", tool=cap.id)
        if approval_needed(cap) and cap.id not in p.approved:
            raise IronError("NOT_APPROVED", f"'{cap.id}' (risk: {cap.risk}) is not approved.", tool=cap.id)
        if not is_read(cap) and not dry_run and p.mode != "read_write":
            raise IronError("READ_ONLY", "This adapter is in read-only mode.", tool=cap.id)

    # ---- connection --------------------------------------------------------------------------------------

    def driver(self) -> Driver:
        if self._driver is None or not self._driver.alive():
            self._driver = self._connect(self.contract, self.policy)
        return self._driver

    def version_note(self) -> str:
        """Empty when the running program is the one that was mapped."""
        exe = self.driver().exe()
        if not exe:
            return ""
        from ..discover.binary import identify, sha256

        if sha256(Path(exe)) == self.contract.app.sha256:
            return ""
        return (
            f"The application is now version {identify(Path(exe)).version or '?'}; "
            f"this adapter was made for {self.contract.app.version or '?'}."
        )

    def status(self) -> dict[str, Any]:
        shown = {c.id for c in self.visible()}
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
        try:
            self._driver = None  # look again: the program may have been restarted
            Navigator(self.driver(), self.contract.model, self.settle)
            out |= {"connected": True, "ready": True, "version_warning": self.version_note()}
        except IronError as e:
            out |= {"connected": e.name not in {"APP_NOT_RUNNING"}, "ready": False, "problem": e.to_dict()}
        return out

    # ---- execution ---------------------------------------------------------------------------------------

    def call(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Never raises: a failure comes back as a structured error."""
        started, args = time.monotonic(), dict(arguments or {})
        cap = self.contract.capability(name)
        dry_run = bool(args.pop("dry_run", True)) if cap and not is_read(cap) else False
        try:
            if cap is None:
                raise IronError("UNKNOWN_CAPABILITY", f"There is no tool '{name}'.")
            self._validate(cap, arguments or {})
            self._gate(cap, dry_run)
            result = self._com_call(cap, args, dry_run) if cap.backend == "com" else self._ui_call(cap, args, dry_run)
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
        self.audit_file.parent.mkdir(parents=True, exist_ok=True)
        with self.audit_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")

    def _ui_call(self, cap: Capability, args: dict[str, Any], dry_run: bool) -> dict[str, Any]:
        driver = self.driver()
        warning = self.version_note()
        if warning and not is_read(cap) and not dry_run and not self.policy.allow_version_mismatch:
            raise IronError("VERSION_CHANGED", warning)
        nav = Navigator(driver, self.contract.model, self.settle)
        screen = self.contract.model.screen(cap.screen)
        result: dict[str, Any] = {"success": True}
        try:
            nav.go(screen.entry if screen else [])
            if cap.kind == "read":
                root = driver.tree(nav.window)
                from ..identify import resolve

                result["fields"] = {
                    s.param: driver.get_value(resolve(self._elements[s.element], root)) for s in cap.steps
                }
            elif cap.kind == "table":
                result |= self._table(cap, args, nav, driver)
            elif dry_run:
                result |= self._plan(cap, args, nav, driver)
            else:
                result |= self._write(cap, args, nav, driver)
        except IronError:
            self._leave(nav)
            raise
        self._leave(nav)
        if warning:
            result["warning"] = warning
        return result

    @staticmethod
    def _leave(nav: Navigator) -> None:
        """Close what we opened. If that fails, the next call reports the window that is in the way."""
        try:
            nav.leave()
        except IronError:
            pass

    def _table(self, cap: Capability, args: dict, nav: Navigator, driver: Driver) -> dict[str, Any]:
        element = self._elements[cap.steps[0].element]
        limit, offset = args.get("limit", 100), args.get("offset", 0)
        rows, total = driver.rows(nav.find(element), limit, offset)
        columns = element.columns
        shaped = [dict(zip(columns, r, strict=False)) if len(columns) >= len(r) > 0 else {"cells": r} for r in rows]
        return {
            "columns": columns,
            "rows": shaped,
            "total": total,
            "offset": offset,
            "has_more": offset + len(rows) < total,
        }

    def _targets(self, cap: Capability, args: dict, nav: Navigator) -> list[tuple[str, Node, Any]]:
        return [
            (s.param, nav.find(self._elements[s.element]), args[s.param])
            for s in cap.steps
            if s.op == "set" and s.param in args
        ]

    def _plan(self, cap: Capability, args: dict, nav: Navigator, driver: Driver) -> dict[str, Any]:
        plan = [{"set": p, "from": driver.get_value(n), "to": v} for p, n, v in self._targets(cap, args, nav)]
        for s in cap.steps:
            if s.op == "invoke":
                element = self._elements[s.element]
                if element.visual_hash:
                    self._look(element, nav, driver)
                elif element.role != "MenuItem":
                    nav.find(element)
                plan.append({"press": element.label})
        return {"dry_run": True, "plan": plan, "note": "Nothing was changed. Call again with dry_run false to do this."}

    def _write(self, cap: Capability, args: dict, nav: Navigator, driver: Driver) -> dict[str, Any]:
        written = {}
        for param, node, value in self._targets(cap, args, nav):
            before = driver.get_value(node)
            driver.set_value(node, value)
            actual = driver.get_value(node)
            if str(actual).strip() != str(value).strip():
                raise IronError("READBACK_MISMATCH", f"'{param}' does not hold the value that was typed.", field=param)
            written[param] = {"from": before, "to": actual}
        out: dict[str, Any] = {"dry_run": False, "written": written}
        press = [self._elements[s.element] for s in cap.steps if s.op == "invoke"]
        for element in press:
            known = {w.handle for w in driver.windows()}
            if element.visual_hash:
                self._look(element, nav, driver)
                x, y, w, h = element.rect
                driver.click_at(nav.window, x + w / 2, y + h / 2)
            else:
                nav.press(element)
            out["pressed"] = element.label
            out |= self._aftermath(driver, nav, known)
        return out

    @staticmethod
    def _look(element: Element, nav: Navigator, driver: Driver) -> None:
        """A control known only by sight must still look the same, in the same place, before it is clicked."""
        from ..pixels import crop, dhash, distance

        if distance(dhash(crop(driver.capture(nav.window), element.rect)), element.visual_hash) > 8:
            raise IronError(
                "ELEMENT_NOT_FOUND", f"'{element.label}' does not look the way it did.", element=element.key
            )

    def _aftermath(self, driver: Driver, nav: Navigator, known: set[int]) -> dict[str, Any]:
        """What the application did next. A message box is its answer, so pass the words on."""
        if not driver.alive():
            return {"application_closed": True}
        found = nav.wait(lambda: [w for w in driver.windows() if w.handle not in known], 0.6)
        messages = []
        for window in reversed(found or []):
            tree = driver.tree(window)
            message = {"title": window.name, "text": " ".join(texts(tree))}
            choices = buttons(tree)
            if SIGN_IN.search(window.name):
                message["left_open"] = "It asks for a sign-in, which a person must complete."
            elif len(choices) == 1:
                driver.invoke(choices[0])
                nav.wait(lambda w=window: w.handle not in {x.handle for x in driver.windows()})
            else:
                message["left_open"] = f"It offers a choice a person should make: {[b.name for b in choices]}"
            messages.append(message)
        out: dict[str, Any] = {}
        if messages:
            out = {
                "messages": messages,
                "note": "The application answered with a message. Read it: the action may have been refused.",
            }
        windows = driver.windows()
        status = status_text(driver.tree(windows[0])) if windows and windows[0].enabled else ""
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
        import pythoncom
        import win32com.client

        try:
            target = self._com.get(spec["progid"]) or win32com.client.dynamic.Dispatch(spec["progid"])
            self._com[spec["progid"]] = target
            ole = target._oleobj_
            dispid = ole.GetIDsOfNames(spec["member"])
            given = [args.get(p, pythoncom.Missing) for p in spec["params"]]
            while given and given[-1] is pythoncom.Missing:
                given.pop()
            how = pythoncom.DISPATCH_PROPERTYGET if spec["kind"] == "get" else pythoncom.DISPATCH_METHOD
            value = ole.Invoke(dispid, 0, how, True, *given)
        except pythoncom.com_error as e:
            self._com.pop(spec["progid"], None)
            detail = (e.excepinfo[2] if e.excepinfo else "") or e.strerror
            raise IronError("BACKEND_ERROR", f"{cap.title} failed: {detail}", hresult=e.hresult & 0xFFFFFFFF) from e
        return {"success": True, "dry_run": False, "result": _plain(value)}


def _plain(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, tuple | list):
        return [_plain(v) for v in value]
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return f"<{type(value).__name__}: an object, which cannot be returned as JSON>"
