"""Programs and COM classes that ship with Windows."""

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from live import only_windows, running

from irontranslator.drivers.base import poll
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


@pytest.fixture
def own_key():
    """The same window and the same code, but kept under this user's settings, which are removed afterwards."""
    import winreg

    from irontranslator.runtime import grants

    yield grants
    for key in (grants.KEY, grants.KEY.rpartition("\\")[0]):
        try:
            winreg.DeleteKeyEx(winreg.HKEY_CURRENT_USER, key, winreg.KEY_WOW64_64KEY)
        except FileNotFoundError:
            pass


@pytest.mark.parametrize("answer", ["Yes", "No"])
def test_the_question_says_what_will_be_allowed(own_key, tmp_path, answer):
    import psutil

    from irontranslator.drivers.uia import UiaDriver
    from irontranslator.identify import texts

    folder = tmp_path / "Zo\u00eb's 100% ledger"
    asked = Policy(mode="read_write", approved=["clients_delete_client"], blocked=["file_exit"])
    grant = own_key.Grant(contract="new", policy=asked)

    def box():
        shells = (p for p in psutil.Process().children() if p.name() == "powershell.exe")
        found = [d for p in shells if (d := UiaDriver(p.pid)).windows()]
        return found[0] if found else None

    with ThreadPoolExecutor(1) as pool:
        said = pool.submit(own_key.confirm, folder, grant, "CurrentUser", "open")
        driver = poll(box, 30)
        window = driver.tree(driver.windows()[0])
        shown = " ".join(texts(window))
        assert str(folder).lower() in shown and "Change data: YES" in shown
        assert "clients_delete_client" in shown and "file_exit" in shown
        driver.invoke(next(n for n in window.walk() if n.role == "Button" and n.name.replace("&", "") == answer))
        assert said.result(20) == (answer == "Yes")
    assert own_key.read(folder, "HKEY_CURRENT_USER") == (grant if answer == "Yes" else None)
    assert own_key.read(folder) is None  # what counts is kept elsewhere
