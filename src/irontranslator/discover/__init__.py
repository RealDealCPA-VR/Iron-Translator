"""Find every programmatic way into an application, with evidence, and rank them."""

from __future__ import annotations

import os
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

from ..models import Discovery, SdkFinding
from .binary import identify, inspect_library, sha256

__all__ = ["discover", "identify", "rank"]

_DATA = {
    ".dbf": "dBASE/FoxPro table",
    ".mdb": "Access database",
    ".accdb": "Access database",
    ".sqlite": "SQLite database",
    ".sqlite3": "SQLite database",
    ".db": "database",
    ".db3": "SQLite database",
    ".fdb": "Firebird database",
    ".gdb": "InterBase database",
    ".mdf": "SQL Server database",
    ".sdf": "SQL CE database",
    ".btr": "Btrieve file",
}
_DOCS = {".chm", ".hlp"}
_DOC_WORDS = ("sdk", "api", "developer", "integration", "automation", "interop")
_API_WORDS = ("sdk", "api", "interop", "automation", "access", "client", "connector", "interface", "integration")
# A program installed straight into one of these does not own the folder's other files.
_SHARED = {
    Path(os.environ.get(v, "")).resolve()
    for v in ("WINDIR", "ProgramFiles", "ProgramFiles(x86)", "USERPROFILE")
    if os.environ.get(v)
}
_SHARED |= {p / s for p in list(_SHARED) for s in ("System32", "SysWOW64", "Desktop", "Downloads")}


def _files(root: Path, limit: int, depth: int = 4) -> Iterator[Path]:
    count = 0
    for folder, dirs, names in os.walk(root):
        if len(Path(folder).relative_to(root).parts) >= depth:
            dirs.clear()
        for name in names:
            count += 1
            if count > limit:
                return
            yield Path(folder) / name


def discover(
    exe: Path,
    extra_dirs: list[Path] | None = None,
    hints: list[str] | None = None,
    max_files: int = 8000,
    max_libraries: int = 60,
) -> Discovery:
    """`extra_dirs`: where a separately installed SDK lives. `hints`: vendor or product words to look for."""
    exe = exe.resolve()
    app = identify(exe)
    home = exe.parent
    own = home not in _SHARED
    roots = ([home] if own else []) + [d.resolve() for d in extra_dirs or []]
    findings: list[SdkFinding] = []
    for root in roots:
        findings += _scan_files(root, exe, max_files, max_libraries)
    if sys.platform == "win32":
        from . import com

        findings += com.scan_classes(roots, hints or [])
        findings += com.scan_odbc(roots, hints or [])
        if own:
            findings += com.scan_url_protocols(home)
        findings += _typelibs(findings)
        for f in findings:
            if f.kind == "com" and Path(f.path).is_file():
                f.details["sha256"] = sha256(Path(f.path))
    findings += _ports(exe)
    unique = {f.id: f for f in findings}
    result = Discovery(app=app, findings=list(unique.values()))
    result.recommendation = rank(result)
    return result


def _scan_files(root: Path, exe: Path, max_files: int, max_libraries: int) -> list[SdkFinding]:
    found: list[SdkFinding] = []
    libraries: list[Path] = []
    data: Counter[str] = Counter()
    for path in _files(root, max_files):
        ext, low = path.suffix.lower(), path.name.lower()
        if ext in _DATA:
            data[ext] += 1
        elif ext in (".tlb", ".olb"):
            found.append(
                SdkFinding(
                    id=f"typelib:{low}", kind="typelib", name=path.name, path=str(path), evidence="type library file"
                )
            )
        elif ext in _DOCS or (
            ext in (".pdf", ".htm", ".html", ".xsd", ".wsdl", ".h", ".idl") and any(w in low for w in _DOC_WORDS)
        ):
            found.append(
                SdkFinding(
                    id=f"doc:{low}",
                    kind="documentation",
                    name=path.name,
                    path=str(path),
                    evidence="file in the install folder",
                )
            )
        elif ext == ".dll" or (ext == ".exe" and path != exe):
            libraries.append(path)
    # A count is enough: the names of data files and their folders are often the names of clients.
    for ext, count in data.items():
        found.append(
            SdkFinding(
                id=f"data:{root}:{ext}".lower(),
                kind="data_file",
                name=f"{_DATA[ext]} (*{ext})",
                path=str(root),
                evidence=f"{count} file(s) in this folder and below",
            )
        )
    # Likely API libraries first, so a large install still reports the useful ones.
    libraries.sort(key=lambda p: (not any(w in p.stem.lower() for w in _API_WORDS), len(p.parts), p.name.lower()))
    for path in libraries[:max_libraries]:
        if path.suffix.lower() == ".exe":
            if _is_console(path):
                found.append(
                    SdkFinding(
                        id=f"cli:{path.name.lower()}",
                        kind="cli",
                        name=path.name,
                        path=str(path),
                        evidence="console program in the install folder (not run)",
                    )
                )
            continue
        kind, members, details = inspect_library(path)
        if kind and members:
            found.append(
                SdkFinding(
                    id=f"{kind}:{path.name.lower()}",
                    kind=kind,
                    name=path.name,
                    path=str(path),
                    evidence="public types in metadata" if kind == "dotnet" else "export table",
                    details=details,
                    members=members,
                )
            )
    return found


def _is_console(path: Path) -> bool:
    import pefile

    try:
        with pefile.PE(str(path), fast_load=True) as pe:
            return pe.OPTIONAL_HEADER.Subsystem == 3
    except (pefile.PEFormatError, OSError):
        return False


def _typelibs(findings: list[SdkFinding]) -> list[SdkFinding]:
    """Read the members of each type library a COM class points to."""
    from .com import read_typelib, typelib_path

    out: list[SdkFinding] = []
    paths: dict[str, str] = {}
    for f in findings:
        if f.kind == "typelib":
            paths[f.path] = f.id
        elif f.kind == "com":
            path = typelib_path(f.details["typelib"]) if f.details.get("typelib") else ""
            path = path or (f.path if f.path.lower().endswith((".dll", ".ocx", ".exe")) else "")
            if path:
                paths.setdefault(path, f"typelib:{Path(path).name.lower()}")
                f.details["typelib_path"] = path
    for path, fid in paths.items():
        members, details = read_typelib(path)
        if members:
            out.append(
                SdkFinding(
                    id=fid,
                    kind="typelib",
                    name=details["library"],
                    path=path,
                    evidence="read from the type library",
                    details=details,
                    members=members,
                )
            )
    return out


def _ports(exe: Path) -> list[SdkFinding]:
    """Ports the program listens on, if it is running."""
    import psutil

    found = []
    for p in psutil.process_iter(["exe"]):
        if not p.info["exe"] or Path(p.info["exe"]) != exe:
            continue
        try:
            connections = p.net_connections(kind="tcp")
        except psutil.Error:
            continue
        found += [
            SdkFinding(
                id=f"port:{c.laddr.port}",
                kind="local_port",
                name=f"TCP {c.laddr.port}",
                evidence=f"the running program listens on {c.laddr.ip}:{c.laddr.port}",
                details={"address": c.laddr.ip, "port": c.laddr.port},
            )
            for c in connections
            if c.status == psutil.CONN_LISTEN
        ]
    return found


def rank(d: Discovery) -> list[str]:
    """Routes worth trying, best first. An SDK survives a redesign; a screen does not."""
    by_kind = {k: [f for f in d.findings if f.kind == k] for k in {f.kind for f in d.findings}}
    names = lambda k: ", ".join(f.name for f in by_kind[k][:4])  # noqa: E731
    lines = []
    if "com" in by_kind:
        creatable = [f for f in by_kind["com"] if f.details.get("progid")]
        lines.append(
            f"COM automation: {len(creatable)} class(es) with a ProgID ({names('com')}). The most stable "
            "route; check its bitness and whether it needs a sign-in."
        )
    if "dotnet" in by_kind and any(any(w in f.name.lower() for w in _API_WORDS) for f in by_kind["dotnet"]):
        lines.append(f".NET libraries that look like an API: {names('dotnet')}. Usable from a .NET bridge process.")
    if "odbc_driver" in by_kind or "odbc_dsn" in by_kind:
        kind = "odbc_dsn" if "odbc_dsn" in by_kind else "odbc_driver"
        lines.append(f"ODBC: {names(kind)}. Good for bulk reads. Treat as read-only until writes are proven safe.")
    if "local_port" in by_kind:
        lines.append(f"The program listens locally on {names('local_port')}; it may have a local API.")
    if "cli" in by_kind:
        lines.append(f"Command-line programs: {names('cli')}. Read their help before running them.")
    if "data_file" in by_kind:
        lines.append(f"Data files: {names('data_file')}. Read copies only; writing them directly risks corruption.")
    lines.append("User interface: always available, and the fallback when nothing above covers a task.")
    counts = Counter(f.kind for f in d.findings)
    if not counts:
        lines.insert(0, "No SDK, COM class, driver or service was found for this program.")
    return lines
