"""COM classes and type libraries, from the registry. The registry is what `CreateObject` uses, so it
settles arguments that documentation cannot: a vendor's manual can print a ProgID that was never registered."""

from __future__ import annotations

import os
import re
import winreg
from collections.abc import Iterator
from pathlib import Path

from ..models import SdkFinding, SdkMember, SdkParam

_VIEWS = ((64, winreg.KEY_WOW64_64KEY), (32, winreg.KEY_WOW64_32KEY))
_TYPES = {
    2: "integer",
    3: "integer",
    4: "number",
    5: "number",
    6: "number",
    7: "date",
    8: "string",
    9: "object",
    11: "boolean",
    12: "any",
    13: "object",
    14: "number",
    16: "integer",
    17: "integer",
    18: "integer",
    19: "integer",
    20: "integer",
    21: "integer",
    22: "integer",
    23: "integer",
    24: "none",
    25: "none",
}


def _subkeys(key) -> Iterator[str]:
    i = 0
    while True:
        try:
            yield winreg.EnumKey(key, i)
        except OSError:
            return
        i += 1


def _value(root, path: str, name: str = "", access: int = 0) -> str:
    try:
        with winreg.OpenKey(root, path, 0, winreg.KEY_READ | access) as k:
            return str(winreg.QueryValueEx(k, name)[0])
    except OSError:
        return ""


def file_of(command: str) -> str:
    """The file in a registry command such as `"C:\\x\\a.exe" /Automation` or a file:/// CodeBase."""
    text = os.path.expandvars(command.strip())
    if text.lower().startswith("file:///"):
        return text[8:].replace("/", "\\")
    if text.startswith('"'):
        return text[1:].split('"')[0]
    found = re.match(r"(.+?\.(?:exe|dll|ocx|tlb|olb))\b", text, re.I)
    return found.group(1) if found else text


def scan_classes(roots: list[Path], hints: list[str]) -> list[SdkFinding]:
    """Classes whose server file is under one of `roots`, or whose ProgID or .NET assembly names a hint."""
    prefixes = [str(r).lower().rstrip("\\") + "\\" for r in roots]
    marks = [h.lower() for h in hints if len(h) >= 4]
    found: dict[str, SdkFinding] = {}
    for bits, view in _VIEWS:
        try:
            clsids = winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "CLSID", 0, winreg.KEY_READ | view)
        except OSError:
            continue
        with clsids:
            for clsid in _subkeys(clsids):
                for server in ("InprocServer32", "LocalServer32"):
                    command = _value(clsids, f"{clsid}\\{server}", access=view)
                    if not command:
                        continue
                    codebase = assembly = ""
                    if "mscoree" in command.lower():
                        codebase = _value(clsids, f"{clsid}\\{server}", "CodeBase", view)
                        assembly = _value(clsids, f"{clsid}\\{server}", "Assembly", view)
                    path = file_of(codebase or command)
                    progid = ""
                    hit = path.lower().startswith(tuple(prefixes)) if prefixes else False
                    if not hit and marks:
                        progid = _value(clsids, f"{clsid}\\ProgID", access=view)
                        hit = any(m in f"{progid} {assembly}".lower() for m in marks)
                    if not hit:
                        continue
                    progid = progid or _value(clsids, f"{clsid}\\ProgID", access=view)
                    fid = f"com:{progid or clsid}"
                    if fid in found:
                        found[fid].details["bitness"] = "both"
                        continue
                    found[fid] = SdkFinding(
                        id=fid,
                        kind="com",
                        name=progid or _value(clsids, clsid, access=view) or clsid,
                        path=path,
                        evidence=f"HKCR\\CLSID\\{clsid}\\{server} ({bits}-bit)",
                        details={
                            "clsid": clsid,
                            "progid": progid,
                            "bitness": bits,
                            "server": server,
                            "typelib": _value(clsids, f"{clsid}\\TypeLib", access=view),
                            "assembly": assembly,
                        },
                    )
    return list(found.values())


def typelib_path(guid: str) -> str:
    """The newest registered file for a type library GUID."""
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, f"TypeLib\\{guid}") as versions:
            for version in sorted(_subkeys(versions), key=_version, reverse=True):
                for lcid in ("0", "409", "9"):
                    for platform in ("win64", "win32"):
                        path = _value(versions, f"{version}\\{lcid}\\{platform}")
                        if path:
                            return os.path.expandvars(path)
    except OSError:
        pass
    return ""


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(p, 16) if re.fullmatch(r"[0-9a-fA-F]+", p) else 0 for p in text.split("."))


def read_typelib(path: str, limit: int = 600) -> tuple[list[SdkMember], dict]:
    """Members of every dispatchable interface, and which creatable class offers which interface."""
    import pythoncom

    try:
        lib = pythoncom.LoadTypeLib(path)
    except pythoncom.com_error:
        return [], {}
    members: list[SdkMember] = []
    classes: dict[str, dict] = {}
    for i in range(lib.GetTypeInfoCount()):
        info, attr, name = lib.GetTypeInfo(i), lib.GetTypeInfo(i).GetTypeAttr(), lib.GetDocumentation(i)[0]
        if attr.typekind == pythoncom.TKIND_COCLASS:
            default = next(
                (
                    info.GetRefTypeInfo(info.GetRefTypeOfImplType(n)).GetDocumentation(-1)[0]
                    for n in range(attr.cImplTypes)
                    if info.GetImplTypeFlags(n) == 1
                ),
                "",
            )
            classes[name] = {"interface": default, "clsid": str(attr.iid), "creatable": bool(attr.wTypeFlags & 2)}
        elif attr.typekind == pythoncom.TKIND_DISPATCH:
            for f in range(attr.cFuncs):
                if len(members) >= limit:
                    break
                desc = info.GetFuncDesc(f)
                if desc.wFuncFlags & 0x41 or 0x60000000 <= desc.memid <= 0x60010003:
                    continue  # restricted, hidden, or IDispatch's own plumbing
                names = info.GetNames(desc.memid)
                params = [
                    SdkParam(
                        name=names[n + 1] if n + 1 < len(names) else f"arg{n + 1}",
                        type=_type(a[0]),
                        optional=n >= len(desc.args) - max(desc.cParamsOpt, 0) or bool(a[1] & 0x30),
                        out=bool(a[1] & 2),
                    )
                    for n, a in enumerate(desc.args)
                ]
                kind = {1: "method", 2: "get"}.get(desc.invkind, "put")
                members.append(
                    SdkMember(
                        interface=name,
                        name=names[0],
                        kind=kind,
                        params=params,
                        returns=_type(desc.rettype[0]),
                        doc=info.GetDocumentation(desc.memid)[1] or "",
                    )
                )
    return members, {"library": lib.GetDocumentation(-1)[0], "classes": classes}


def _type(desc) -> str:
    vt = desc[0] if isinstance(desc, tuple) else desc
    if vt == 26 and isinstance(desc, tuple):  # pointer: describe what it points to
        return _type(desc[1])
    if vt == 29:
        return "object"
    return "array" if vt & 0x2000 or vt == 27 else _TYPES.get(vt & 0xFFF, "any")


def scan_url_protocols(exe_dir: Path) -> list[SdkFinding]:
    found = []
    prefix = str(exe_dir).lower()
    for base in (r"SOFTWARE\Classes",):
        for hive, label in ((winreg.HKEY_LOCAL_MACHINE, "HKLM"), (winreg.HKEY_CURRENT_USER, "HKCU")):
            try:
                root = winreg.OpenKey(hive, base)
            except OSError:
                continue
            with root:
                for name in _subkeys(root):
                    if name.startswith(".") or "." in name:
                        continue
                    command = _value(root, f"{name}\\shell\\open\\command")
                    if command and file_of(command).lower().startswith(prefix):
                        try:
                            with winreg.OpenKey(root, name) as k:
                                winreg.QueryValueEx(k, "URL Protocol")
                        except OSError:
                            continue
                        found.append(
                            SdkFinding(
                                id=f"url:{name}",
                                kind="url_protocol",
                                name=f"{name}:",
                                path=file_of(command),
                                evidence=f"{label}\\{base}\\{name}",
                                details={"command": command},
                            )
                        )
    return found


def scan_odbc(roots: list[Path], hints: list[str]) -> list[SdkFinding]:
    """Drivers and data sources that belong to the application."""
    prefixes = tuple(str(r).lower() for r in roots)
    marks = [h.lower() for h in hints if len(h) >= 4]
    found: dict[str, SdkFinding] = {}

    def ours(text: str, path: str) -> bool:
        return path.lower().startswith(prefixes) or any(m in f"{text} {path}".lower() for m in marks)

    for bits, view in _VIEWS:
        base = r"SOFTWARE\ODBC\ODBCINST.INI"
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base, 0, winreg.KEY_READ | view) as k:
                for name in _subkeys(k):
                    path = _value(k, name, "Driver", view)
                    if path and ours(name, os.path.expandvars(path)):
                        found.setdefault(
                            f"odbc_driver:{name}:{bits}",
                            SdkFinding(
                                id=f"odbc_driver:{name}:{bits}",
                                kind="odbc_driver",
                                name=name,
                                path=path,
                                evidence=f"HKLM\\{base}\\{name} ({bits}-bit)",
                                details={"bitness": bits},
                            ),
                        )
        except OSError:
            pass
        for hive, label in ((winreg.HKEY_LOCAL_MACHINE, "HKLM"), (winreg.HKEY_CURRENT_USER, "HKCU")):
            base = r"SOFTWARE\ODBC\ODBC.INI"
            try:
                with winreg.OpenKey(hive, base, 0, winreg.KEY_READ | view) as k:
                    for name in _subkeys(k):
                        path = _value(k, name, "Driver", view)
                        if path and ours(name, path):
                            found.setdefault(
                                f"odbc_dsn:{name}",
                                SdkFinding(
                                    id=f"odbc_dsn:{name}",
                                    kind="odbc_dsn",
                                    name=name,
                                    path=path,
                                    evidence=f"{label}\\{base}\\{name} ({bits}-bit)",
                                    details={"bitness": bits},
                                ),
                            )
            except OSError:
                pass
    return list(found.values())
