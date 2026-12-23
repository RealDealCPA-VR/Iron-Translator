"""The machine-readable model of an application. `Contract` is the file every later stage reads."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .errors import IronError

SCHEMA_VERSION = "1.0"


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Risk(StrEnum):
    READ = "read"
    NAVIGATE = "navigate"
    WRITE = "write"
    DESTRUCTIVE = "destructive"
    EXTERNAL = "external"  # leaves the machine: send, file, pay, print
    SESSION = "session"  # exit, log out
    UNKNOWN = "unknown"  # fail closed: treated like destructive


class AppIdentity(Model):
    name: str
    exe: str
    version: str = ""
    product: str = ""
    company: str = ""
    sha256: str = ""
    bitness: int = 0
    toolkits: list[str] = []


class Element(Model):
    """One control. `automation_id`, `name` and `container` locate it; values are never stored."""

    key: str
    screen: str
    role: str
    name: str = ""
    label: str = ""
    param: str = ""
    automation_id: str = ""
    class_name: str = ""
    container: list[str] = []
    index: int = 0
    siblings: int = Field(default=1, description="How many controls shared this role, name and container")
    patterns: list[str] = []
    options: list[str] = []
    columns: list[str] = []
    risk: Risk = Risk.UNKNOWN
    read_only: bool = False
    password: bool = False
    rect: list[float] = Field(default=[], description="x, y, width, height as fractions of the window")
    visual_hash: str = Field(default="", description="dHash of the control's pixels, for vision-only controls")


class Step(Model):
    """One action. `element` is a key in the contract; `param` names the input that supplies the value."""

    op: Literal["select_tab", "open_dialog", "set", "invoke", "read", "read_table", "com_call"]
    element: str = ""
    param: str = ""


class Screen(Model):
    id: str
    title: str
    kind: Literal["main", "tab", "dialog"]
    parent: str = ""
    entry: list[Step] = Field(default=[], description="Steps that reach this screen from the main window")
    elements: list[Element] = []


class AppModel(Model):
    app: AppIdentity
    explored_at: str = Field(default_factory=now)
    policy: str = "navigate"
    screens: list[Screen] = []
    skipped: list[dict[str, str]] = Field(default=[], description="Controls exploration left alone, and why")
    notes: list[str] = []

    def elements(self) -> dict[str, Element]:
        return {e.key: e for s in self.screens for e in s.elements}

    def screen(self, screen_id: str) -> Screen | None:
        return next((s for s in self.screens if s.id == screen_id), None)


class SdkParam(Model):
    name: str
    type: str = "any"
    optional: bool = False
    out: bool = False


class SdkMember(Model):
    interface: str
    name: str
    kind: Literal["method", "get", "put"] = "method"
    params: list[SdkParam] = []
    returns: str = "any"
    doc: str = ""


class SdkFinding(Model):
    """An integration route found on the machine, with the evidence for it."""

    id: str
    kind: Literal[
        "com",
        "typelib",
        "dotnet",
        "native_dll",
        "odbc_driver",
        "odbc_dsn",
        "url_protocol",
        "local_port",
        "cli",
        "data_file",
        "documentation",
    ]
    name: str
    path: str = ""
    evidence: str = ""
    details: dict[str, Any] = {}
    members: list[SdkMember] = []


class Discovery(Model):
    app: AppIdentity
    scanned_at: str = Field(default_factory=now)
    findings: list[SdkFinding] = []
    recommendation: list[str] = []


class Capability(Model):
    """One thing the application can do, as a callable tool."""

    id: str
    title: str
    description: str
    kind: Literal["read", "fill", "submit", "table", "command", "com"]
    backend: Literal["ui", "com", "vision"] = "ui"
    risk: Risk
    screen: str = ""
    anchor: str = Field(
        default="", description="Element or SDK member this capability is built on; stable across drift"
    )
    steps: list[Step] = []
    input_schema: dict[str, Any] = {}
    output_schema: dict[str, Any] = {}
    enabled: bool = True
    disabled_reason: str = ""
    com: dict[str, Any] = {}


class Contract(Model):
    schema_version: str = SCHEMA_VERSION
    revision: int = 1
    created_at: str = Field(default_factory=now)
    app: AppIdentity
    model: AppModel
    discovery: Discovery | None = None
    capabilities: list[Capability] = []
    fingerprint: str = ""

    def capability(self, cap_id: str) -> Capability | None:
        return next((c for c in self.capabilities if c.id == cap_id), None)

    def seal(self) -> Contract:
        """Stamp the hash of the interface: what callers and locators depend on, not timestamps."""
        body = {
            "elements": [e.model_dump(exclude={"rect"}) for e in self.model.elements().values()],
            "capabilities": [c.model_dump() for c in self.capabilities],
        }
        self.fingerprint = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        return self


class Policy(Model):
    """The operator's decisions for one adapter. Read by the runtime on every call."""

    mode: Literal["read_only", "read_write"] = "read_only"
    approved: list[str] = Field(default=[], description="Destructive, external, session, unknown and SDK tools allowed")
    blocked: list[str] = []
    allow_launch: bool = False
    launch_args: list[str] = []
    allow_version_mismatch: bool = False


def save(obj: BaseModel, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(obj.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    tmp.replace(path)
    return path


def load[T: BaseModel](cls: type[T], path: Path) -> T:
    try:
        return cls.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValidationError) as e:
        what = (
            "; ".join(f"{'.'.join(map(str, x['loc'])) or 'file'}: {x['msg']}" for x in e.errors()[:3])
            if (isinstance(e, ValidationError))
            else e.strerror
        )
        raise IronError("BAD_FILE", f"{path} could not be read: {what}") from e
