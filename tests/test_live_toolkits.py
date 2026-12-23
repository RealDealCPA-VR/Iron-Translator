"""Two small programs with what the example lacks: big lists, data grids, slow and nameless message boxes, WPF."""

import subprocess
from pathlib import Path

import pytest
from live import only_windows, running

from irontranslator.explore.crawler import Explorer
from irontranslator.mapping.build import build_contract
from irontranslator.models import Policy
from irontranslator.runtime.engine import Engine
from irontranslator.verify.suite import verify

pytestmark = [pytest.mark.live, only_windows]


@pytest.fixture(scope="module", params=["Grid", "Wpf"])
def program(request, tmp_path_factory):
    from build import CSC

    from irontranslator.discover import identify

    exe = tmp_path_factory.mktemp("apps") / f"{request.param}.exe"
    source = Path(__file__).parent / "apps" / f"{request.param}.cs"
    wpf = Path(CSC).parent / "WPF"
    libraries = ["PresentationFramework", "PresentationCore", "WindowsBase", "System.Xaml"]
    extra = [f"/lib:{wpf}", *(f"/r:{x}.dll" for x in libraries)] if request.param == "Wpf" else []
    subprocess.run([CSC, "/nologo", "/target:winexe", f"/out:{exe}", *extra, source], check=True)
    with running(exe) as driver:
        contract = build_contract(Explorer(driver, identify(exe)).run())
        allowed = Policy(mode="read_write", approved=[c.id for c in contract.capabilities])
        yield request.param, driver, contract, Engine(contract, allowed, connect=lambda *_: driver)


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
    said = {
        c.id: engine.call(c.id, {"dry_run": False})["messages"][0]["text"]
        for c in contract.capabilities
        if c.kind == "submit" and c.id.endswith(("save", "apply"))
    }
    expected = {
        "Grid": {"grid_app_save": "Not saved: period is closed.", "grid_app_apply": "Untitled refusal"},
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
