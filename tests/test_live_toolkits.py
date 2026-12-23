"""Small programs with what the example lacks: big lists, data grids, slow and nameless message boxes, WPF, and
fields that are taken in only when the focus leaves them."""

import ctypes
import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest
from live import only_windows, running

from irontranslator.explore.crawler import Explorer
from irontranslator.mapping.build import build_contract
from irontranslator.models import Policy
from irontranslator.runtime.engine import Engine
from irontranslator.verify.suite import verify

pytestmark = [pytest.mark.live, only_windows]


@contextmanager
def mapped(name, folder):
    from build import CSC

    from irontranslator.discover import identify

    exe = folder / f"{name}.exe"
    source = Path(__file__).parent / "apps" / f"{name}.cs"
    wpf = Path(CSC).parent / "WPF"
    libraries = ["PresentationFramework", "PresentationCore", "WindowsBase", "System.Xaml"]
    extra = [f"/lib:{wpf}", *(f"/r:{x}.dll" for x in libraries)] if name == "Wpf" else []
    subprocess.run([CSC, "/nologo", "/target:winexe", f"/out:{exe}", *extra, source], check=True)
    with running(exe) as driver:
        contract = build_contract(Explorer(driver, identify(exe)).run())
        allowed = Policy(mode="read_write", approved=[c.id for c in contract.capabilities])
        yield driver, contract, Engine(contract, allowed, connect=lambda *_: driver)


@pytest.fixture(scope="module", params=["Grid", "Wpf"])
def program(request, tmp_path_factory):
    with mapped(request.param, tmp_path_factory.mktemp("apps")) as parts:
        yield request.param, *parts


def table(contract, automation_id):
    key = next(k for k, e in contract.model.elements().items() if e.automation_id == automation_id)
    return next(c.id for c in contract.capabilities if c.anchor == key)


def test_everything_verifies(program):
    _, driver, contract, _ = program
    report = verify(contract, lambda *_: driver, allow_writes=True)
    assert report.ok, report.markdown()
    assert len(driver.windows()) == 1


@pytest.mark.parametrize(
    ("app", "grid", "total", "row"),
    [
        ("Grid", "gridOrders", 40, {"Order": "SO-30", "Amount": "300"}),
        ("Grid", "lvVirtual", 3000, {"N": "row 30"}),
        ("Wpf", "lvRows", 500, {"Order": "SO-30", "Amount": "30"}),
        ("Wpf", "dgRows", 500, {"Id": "SO-30", "Amt": "30"}),
    ],
)
def test_rows_off_the_screen_are_read_and_counted(program, app, grid, total, row):
    name, _, contract, engine = program
    if name != app:
        pytest.skip("the other program")
    result = engine.call(table(contract, grid), {"offset": 30, "limit": 1})
    assert (result["rows"], result["total"], result["has_more"]) == ([row], total, True)


def test_nameless_and_slow_message_boxes_are_reported(program):
    name, driver, contract, engine = program
    said = {}
    for tool in contract.capabilities:
        if tool.kind == "submit" and tool.id.endswith(("save", "apply")):
            result = engine.call(tool.id, {"dry_run": False})
            assert result.get("messages"), result
            said[tool.id] = result["messages"][0]["text"]
    expected = {
        "Grid": {"grid_save": "Not saved: period is closed.", "grid_apply": "Untitled refusal"},
        "Wpf": {"entry_save": "Saved it"},
    }
    assert said == expected[name] and len(driver.windows()) == 1


def test_a_menu_command_runs_once_and_only_when_called(program):
    name, driver, _, engine = program
    if name == "Wpf":  # exploring listed the menu; Exit would have closed the program
        assert driver.alive()
        return
    assert driver.windows()[0].name == "Grid App"
    assert engine.call("refresh", {"dry_run": False})["success"]
    assert driver.windows()[0].name == "Grid App - 1"


def test_gaps_are_noted(program):
    name, _, contract, _ = program
    assert any("dtDue" in n for n in contract.model.notes) == (name == "Grid")


def test_fields_are_taken_in_before_the_button_is_pressed(tmp_path):
    with mapped("Commit", tmp_path) as (driver, _, engine):
        save = {"dry_run": False}
        assert engine.call("entry_save", {**save, "name": "new"})["status_bar"] == "Saved new"
        assert engine.call("read_other")["success"]  # its tabs look like buttons, which switch differently

        cleared = engine.call("entry_save", {**save, "name": "newer", "date": "not a date"})
        assert cleared["error"] == "READBACK_MISMATCH" and cleared["context"]["field"] == "date"

        refused = engine.call("entry_save", {**save, "name": "bad"})
        assert refused["error"] == "ACTION_FAILED"
        assert refused["context"]["messages"][0]["text"] == "That name is not allowed."
        assert len(driver.windows()) == 1


def test_reading_does_not_bring_the_program_to_the_front(tmp_path):
    front = ctypes.windll.user32.GetForegroundWindow
    with mapped("Commit", tmp_path) as (driver, _, engine):
        (tmp_path / "2").mkdir()
        with mapped("Grid", tmp_path / "2") as (other, _, _):
            ours = driver.windows()[0].handle
            other.focus(other.windows()[0])
            assert front() != ours
            assert engine.call("read_other")["success"] and engine.call("read_entry")["success"]
            assert front() != ours
