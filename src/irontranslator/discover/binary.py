"""What the program's own files say: version, toolkit, exports, .NET types."""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

import pefile

from ..models import AppIdentity, SdkMember, SdkParam

_TOOLKITS = {
    "msvbvm60.dll": "Visual Basic 6",
    "msvbvm50.dll": "Visual Basic 5",
    "mfc": "MFC",
    "qt5": "Qt 5",
    "qt6": "Qt 6",
    "vcl": "Delphi/C++Builder VCL",
    "jvm.dll": "Java",
    "libcef.dll": "Chromium (CEF)",
    "wxmsw": "wxWidgets",
}
_COM_PLUMBING = {
    "DllCanUnloadNow",
    "DllGetClassObject",
    "DllMain",
    "DllRegisterServer",
    "DllUnregisterServer",
    "DllInstall",
}
_BORING_TYPES = ("<", "Microsoft.", "System.")


@lru_cache(maxsize=64)
def _sha256(path: str, _size: int, _mtime: int) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def sha256(path: Path) -> str:
    st = path.stat()
    return _sha256(str(path), st.st_size, st.st_mtime_ns)


def identify(exe: Path) -> AppIdentity:
    exe = exe.resolve()  # the MCP client starts the server from some other folder
    identity = AppIdentity(name=exe.stem, exe=str(exe), sha256=sha256(exe))
    try:
        pe = pefile.PE(str(exe), fast_load=True)
    except pefile.PEFormatError:
        return identity
    with pe:
        d = pefile.DIRECTORY_ENTRY
        pe.parse_data_directories([d["IMAGE_DIRECTORY_ENTRY_RESOURCE"], d["IMAGE_DIRECTORY_ENTRY_IMPORT"]])
        info = _version_strings(pe)
        identity.bitness = 64 if pe.OPTIONAL_HEADER.Magic == 0x20B else 32
        identity.product = info.get("ProductName", "")
        identity.company = info.get("CompanyName", "")
        identity.version = info.get("FileVersion", "") or _fixed_version(pe)
        generic = "operating system" in identity.product.lower()  # every program that ships with Windows
        identity.name = (info.get("FileDescription") if generic else identity.product) or identity.name
        imports = [i.dll.decode(errors="replace").lower() for i in getattr(pe, "DIRECTORY_ENTRY_IMPORT", [])]
        kits = [name for mark, name in _TOOLKITS.items() if any(i.startswith(mark) for i in imports)]
        if _is_dotnet(pe):
            kits.append(".NET")
            refs, any_cpu = _references(exe)
            identity.bitness = 64 if any_cpu else identity.bitness
            kits += [
                n for r, n in (("System.Windows.Forms", "WinForms"), ("PresentationFramework", "WPF")) if r in refs
            ]
        elif not kits and "user32.dll" in imports:
            kits.append("Win32")
        identity.toolkits = kits
    if (exe.parent / "resources" / "app.asar").exists():
        identity.toolkits.append("Electron")
    return identity


def _version_strings(pe: pefile.PE) -> dict[str, str]:
    out: dict[str, str] = {}
    for block in getattr(pe, "FileInfo", []) or []:
        for entry in block:
            for table in getattr(entry, "StringTable", []):
                out.update({_text(k): _text(v).strip() for k, v in table.entries.items()})
    return out


def _text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _fixed_version(pe: pefile.PE) -> str:
    fixed = getattr(pe, "VS_FIXEDFILEINFO", None)
    if not fixed:
        return ""
    ms, ls = fixed[0].FileVersionMS, fixed[0].FileVersionLS
    return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"


def _is_dotnet(pe: pefile.PE) -> bool:
    return pe.OPTIONAL_HEADER.DATA_DIRECTORY[14].VirtualAddress != 0


def _references(path: Path) -> tuple[set[str], bool]:
    """Referenced assemblies, and whether the program runs as 64-bit despite a 32-bit header (AnyCPU)."""
    import dnfile

    try:
        with dnfile.dnPE(str(path)) as pe:
            table = pe.net.mdtables.AssemblyRef if pe.net and pe.net.mdtables else None
            flags = pe.net.struct.Flags  # 1: IL only, 2: needs a 32-bit process
            return {str(r.Name) for r in table or []}, bool(flags & 1) and not flags & 2
    except Exception:  # a malformed or obfuscated assembly: the caller only loses a hint
        return set(), False


def inspect_library(path: Path, limit: int = 400) -> tuple[str, list[SdkMember], dict]:
    """("dotnet" | "native_dll" | "", members, details) for one DLL or EXE."""
    try:
        with pefile.PE(str(path), fast_load=True) as pe:
            info: dict = {"bitness": 64 if pe.OPTIONAL_HEADER.Magic == 0x20B else 32}
            if _is_dotnet(pe):
                return "dotnet", _dotnet_members(path, limit), info
            pe.parse_data_directories([pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_EXPORT"]])
            exports = [
                s.name.decode(errors="replace")
                for s in getattr(getattr(pe, "DIRECTORY_ENTRY_EXPORT", None), "symbols", [])
                if s.name
            ]
            exports = [n for n in exports if n not in _COM_PLUMBING]
            info["exports"] = len(exports)
            return "native_dll", [SdkMember(interface=path.name, name=n) for n in exports[:limit]], info
    except (pefile.PEFormatError, OSError):
        return "", [], {}


def _dotnet_members(path: Path, limit: int) -> list[SdkMember]:
    """Public methods of public types, from metadata. The assembly is never loaded or run."""
    import dnfile

    members: list[SdkMember] = []
    try:
        with dnfile.dnPE(str(path)) as pe:
            for t in pe.net.mdtables.TypeDef or []:
                full = f"{t.TypeNamespace}.{t.TypeName}".lstrip(".")
                if not t.Flags.tdPublic or full.startswith(_BORING_TYPES):
                    continue
                for ref in t.MethodList or []:
                    m = ref.row
                    if m is None or not m.Flags.mdPublic or str(m.Name).startswith((".", "add_", "remove_")):
                        continue
                    name, kind = str(m.Name), "method"
                    if name.startswith(("get_", "set_")):
                        name, kind = name[4:], "get" if name.startswith("get_") else "put"
                    params = [
                        SdkParam(name=str(p.row.Name))
                        for p in (m.ParamList or [])
                        if p.row is not None and p.row.Sequence
                    ]
                    members.append(SdkMember(interface=full, name=name, kind=kind, params=params))
                    if len(members) >= limit:
                        return members
    except Exception:  # obfuscated or damaged metadata: report what was read
        return members
    return members
