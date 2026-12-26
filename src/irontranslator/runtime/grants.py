"""What a person has allowed, kept where only a Windows administrator can write.

policy.json only asks: an agent that can edit files could edit it. What counts is the part of it that a person has
confirmed for this very contract, stored under HKEY_LOCAL_MACHINE. An ordinary program can neither write there nor
press a button in the elevated window that asks."""

from __future__ import annotations

import base64
import hashlib
import sys
from pathlib import Path

from pydantic import ValidationError

from ..models import Contract, Model, Policy, load

KEY = r"SOFTWARE\IronTranslator\Grants"


class Grant(Model):
    contract: str
    policy: Policy


def digest(contract: Contract) -> str:
    """Changes with anything a tool does. `iron verify` may still switch tools off and on."""
    ignore = {"created_at": True, "capabilities": {"__all__": {"enabled", "disabled_reason"}}}
    return hashlib.sha256(contract.model_dump_json(exclude=ignore).encode()).hexdigest()


def limit(asked: Policy, grant: Grant | None, contract: str) -> Policy:
    """The part of a policy that a person has confirmed. Being stricter than that needs nobody."""
    given = grant.policy if grant and grant.contract == contract else Policy()
    launch = asked.allow_launch and given.allow_launch and asked.launch_args == given.launch_args
    return Policy(
        mode="read_write" if asked.mode == given.mode == "read_write" else "read_only",
        approved=[a for a in asked.approved if a in given.approved],
        blocked=sorted({*asked.blocked, *(grant.policy.blocked if grant else [])}),
        allow_launch=launch,
        launch_args=asked.launch_args if launch else [],
        allow_version_mismatch=asked.allow_version_mismatch and given.allow_version_mismatch,
    )


def blocked(folder: Path) -> list[str]:
    """Every tool blocked in this adapter folder, by policy.json or by what a person confirmed."""
    file, grant = folder / "policy.json", read(folder)
    asked = load(Policy, file).blocked if file.exists() else []
    return sorted({*asked, *(grant.policy.blocked if grant else [])})


def _name(folder: Path) -> str:
    return str(folder.resolve()).lower()


def read(folder: Path, hive: str = "HKEY_LOCAL_MACHINE") -> Grant | None:
    if sys.platform != "win32":
        return None
    import winreg

    try:
        access = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
        with winreg.OpenKey(getattr(winreg, hive), KEY, 0, access) as key:
            return Grant.model_validate_json(winreg.QueryValueEx(key, _name(folder))[0])
    except (OSError, ValidationError):
        return None


# It shows what it is about to store, and nothing else can press Yes: Windows keeps ordinary programs from sending
# input to an elevated one. It is inline, and has no double quotes, so no file of ours runs with those rights.
_ASK = """
$ErrorActionPreference = 'Stop'
function Text($s) { [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($s)) }
function List($s, $x) { if ($x) { $s + ($x -join ', ') } }
$name = Text '%(name)s'; $json = Text '%(json)s'
$grant = ConvertFrom-Json $json; $p = $grant.policy
$key = [Microsoft.Win32.RegistryKey]::OpenBaseKey('%(hive)s', 'Registry64').CreateSubKey('%(key)s')
$old = $key.GetValue($name)
$lines = @(
  'Let AI agents use this adapter as follows?', '', $name, ''
  $(if ($p.mode -eq 'read_write') { 'Change data: YES' } else { 'Change data: no' })
  (List 'Risky tools allowed: ' $p.approved)
  (List 'Tools blocked: ' $p.blocked)
  $(if ($p.allow_launch) { 'Start the program: YES  ' + ($p.launch_args -join ' ') })
  $(if ($p.allow_version_mismatch) { 'Change data in a version that was never checked: YES' })
  $(if ($old -and (ConvertFrom-Json $old).contract -ne $grant.contract) { 'The tools changed since you last agreed.' })
  '', 'Choose Yes only if you asked for this yourself.'
) | Where-Object { $_ -ne $null }
Add-Type -AssemblyName System.Windows.Forms
$top = New-Object Windows.Forms.Form -Property @{ TopMost = $true }
$said = [Windows.Forms.MessageBox]::Show($top, ($lines -join [Environment]::NewLine), 'Iron Translator', 4, 48, 256)
if ($said -ne 'Yes') { exit 1 }
$key.SetValue($name, $json)
exit 0
"""


def confirm(folder: Path, grant: Grant, hive: str = "LocalMachine", verb: str = "runas") -> bool:
    """Ask the person at this computer, through Windows' own prompt. False if they say no, or nobody can be asked."""
    if sys.platform != "win32":
        return False
    import pywintypes
    import win32api
    import win32event
    import win32process
    from win32com.shell import shell

    def pack(text: str) -> str:
        return base64.b64encode(text.encode()).decode()

    script = _ASK % {"name": pack(_name(folder)), "json": pack(grant.model_dump_json()), "hive": hive, "key": KEY}
    try:
        started = shell.ShellExecuteEx(
            fMask=0x40 | 0x100 | 0x400,  # keep the process handle, wait for the prompt, show no error box
            lpVerb=verb,
            lpFile=str(Path(win32api.GetSystemDirectory(), "WindowsPowerShell", "v1.0", "powershell.exe")),
            lpParameters=f'-NoProfile -Command "{script}"',
            nShow=0,
        )
    except pywintypes.error:
        return False
    win32event.WaitForSingleObject(started["hProcess"], win32event.INFINITE)
    return win32process.GetExitCodeProcess(started["hProcess"]) == 0
