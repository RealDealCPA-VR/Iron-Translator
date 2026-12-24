"""Programs and COM classes that ship with Windows."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from live import only_windows, running

from irontranslator.errors import IronError
from irontranslator.models import AppModel, Policy
from irontranslator.runtime.engine import Engine

pytestmark = [pytest.mark.live, only_windows]
CHARMAP = Path(r"C:\Windows\System32\charmap.exe")


def test_character_map():
    from irontranslator.discover import identify
    from irontranslator.explore.crawler import Explorer
    from irontranslator.mapping.build import build_contract
    from irontranslator.verify.suite import verify

    with running(CHARMAP) as driver:
        contract = build_contract(Explorer(driver, identify(CHARMAP)).run())
        assert contract.app.toolkits == ["Win32"]
        assert any("Character Grid" in n for n in contract.model.notes)
        report = verify(contract, lambda *_: driver, allow_writes=True)
        assert report.ok, report.markdown()
        read = next(c for c in contract.capabilities if c.kind == "read")
        fields = Engine(contract, connect=lambda *_: driver).call(read.id)["fields"]
        assert fields["font"] in contract.model.elements()["main/combobox:font"].options


def test_com_from_registry_to_call(tmp_path):
    from irontranslator.discover import discover
    from irontranslator.mapping.build import build_contract

    found = discover(CHARMAP, hints=["Scripting.FileSystemObject"])
    com = next(f for f in found.findings if f.name == "Scripting.FileSystemObject")
    assert com.details["typelib_path"].lower().endswith("scrrun.dll")
    contract = build_contract(AppModel(app=found.app), found)
    tool = contract.capability("com_scripting_file_system_object_folder_exists")
    assert tool.input_schema["required"] == ["FolderSpec"]

    def no_window(*_):
        raise AssertionError("COM needs no window")

    call = {"FolderSpec": str(tmp_path), "dry_run": False}
    assert Engine(contract, Policy(mode="read_write"), connect=no_window).call(tool.id, call)["error"] == "NOT_APPROVED"
    engine = Engine(contract, Policy(mode="read_write", approved=[tool.id]), connect=no_window)
    assert engine.call(tool.id, call)["result"] is True
    assert engine.call(tool.id, {**call, "FolderSpec": str(tmp_path / "no")})["result"] is False
    tool.com["sha256"] = "another"  # the library was updated, though the program was not
    assert engine.call(tool.id, call)["error"] == "VERSION_CHANGED"
    delete = contract.capability("com_scripting_file_system_object_delete_file")
    assert delete.risk == "destructive"


def test_an_sdk_library_in_the_install_folder(tmp_path):
    import subprocess

    from build import CSC

    from irontranslator.discover import discover

    source = tmp_path / "Sdk.cs"
    source.write_text("""namespace Vendor.Sdk { public class Clients {
        public string Find(string clientId, int year) { return null; } public int Count { get { return 0; } }
        internal void Hidden() {} } class Secret { public void No() {} } }""")
    subprocess.run([CSC, "/nologo", "/target:library", f"/out:{tmp_path / 'Vendor.SDK.dll'}", source], check=True)
    (tmp_path / "app.exe").write_bytes(CHARMAP.read_bytes())
    (tmp_path / "CLIENTS.DBF").write_bytes(b"private")
    found = {f.kind: f for f in discover(tmp_path / "app.exe").findings}
    members = {(m.interface, m.name, m.kind, tuple(p.name for p in m.params)) for m in found["dotnet"].members}
    assert members == {
        ("Vendor.Sdk.Clients", "Find", "method", ("clientId", "year")),
        ("Vendor.Sdk.Clients", "Count", "get", ()),
    }
    assert found["data_file"].evidence.startswith("1 file(s)")


def test_a_program_that_closes_while_being_looked_for(monkeypatch):
    from irontranslator.drivers.uia import UiaDriver

    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait()
    listed = SimpleNamespace(info={"pid": gone.pid, "exe": sys.executable, "name": "python.exe"})
    monkeypatch.setattr("psutil.process_iter", lambda *_: [listed])
    with pytest.raises(IronError, match="is not running"):
        UiaDriver.attach(sys.executable)
