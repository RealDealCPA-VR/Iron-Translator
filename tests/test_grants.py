"""policy.json asks; only a person gives."""

import json
import sys

import pytest
from live import iron
from PIL import Image

from irontranslator.adapter.generate import generate
from irontranslator.drivers.fake import FakeDriver
from irontranslator.models import Contract, Policy, Risk, Step, load, save
from irontranslator.pixels import crop, picture
from irontranslator.runtime import grants
from irontranslator.runtime.engine import Engine

WRITE = {"client_id": "A", "dry_run": False, "expected_window": "Smith, John - Ledger"}
DELETE = {"dry_run": False, "expected_window": "Smith, John - Ledger"}
DELETER = "clients_delete_client"


@pytest.fixture
def work(contract, tmp_path):
    save(contract, tmp_path / "contract.json")
    generate(contract, tmp_path / "adapter")
    return tmp_path


def adapter(work, app):
    """A server that has just started, reading the files as they are."""
    folder = work / "adapter"
    contract = load(Contract, folder / "contract.json")
    return Engine(contract, folder / "policy.json", connect=lambda *_: FakeDriver(app), settle=0.2)


def test_an_agent_cannot_allow_itself_by_editing_the_file(work, app, person):
    save(Policy(mode="read_write", approved=[DELETER], allow_version_mismatch=True), work / "adapter" / "policy.json")
    e = adapter(work, app)
    assert e.policy == Policy()
    assert e.call("entry_save", WRITE)["error"] == "READ_ONLY"
    assert e.call(DELETER, DELETE)["error"] == "NOT_APPROVED" and "deleted" not in app.values
    status = e.status()
    assert status["mode"] == "read_only" and "more than a person has allowed" in status["not_confirmed"]


def test_what_a_person_confirms_counts_and_no_more(work, app, person):
    assert iron("policy", work, "--mode", "read_write").exit_code == 0
    e = adapter(work, app)
    assert e.call("entry_save", WRITE)["success"] and "not_confirmed" not in e.status()
    save(Policy(mode="read_write", approved=[DELETER]), work / "adapter" / "policy.json")
    assert e.call(DELETER, DELETE)["error"] == "NOT_APPROVED"


def test_a_no_changes_nothing(work, app, person):
    person["says"] = False
    result = iron("policy", work, "--approve", DELETER)
    assert result.exit_code == 1 and "nothing was changed" in result.output
    assert load(Policy, work / "adapter" / "policy.json") == Policy()


def test_what_an_agent_wrote_does_not_ride_along(work, app, person):
    save(Policy(approved=[DELETER], allow_launch=True), work / "adapter" / "policy.json")
    iron("policy", work, "--mode", "read_write")
    assert adapter(work, app).policy == Policy(mode="read_write")
    assert load(Policy, work / "adapter" / "policy.json") == Policy(mode="read_write")


def test_editing_the_tools_ends_what_was_agreed(work, app, person):
    iron("policy", work, "--mode", "read_write")
    file = work / "adapter" / "contract.json"
    contract = load(Contract, file)
    contract.capability(DELETER).risk = Risk.WRITE  # now it would need no approval
    save(contract, file)
    e = adapter(work, app)
    assert e.call(DELETER, DELETE)["error"] == "READ_ONLY" and "deleted" not in app.values
    assert "tools have changed since you agreed" in iron("policy", work).output
    assert iron("policy", work, "--confirm").exit_code == 0 and adapter(work, app).policy.mode == "read_write"


def test_switching_a_failing_tool_off_and_on_keeps_what_was_agreed(contract):
    before = grants.digest(contract)
    contract.capabilities[0].enabled, contract.capabilities[0].disabled_reason = False, "failed verification: x"
    assert grants.digest(contract) == before


def test_being_stricter_needs_nobody_but_lasts_only_once_confirmed(work, app, person):
    person["says"] = False
    result = iron("policy", work, "--block", DELETER)
    assert result.exit_code == 0 and "could undo it" in result.output
    assert adapter(work, app).policy.blocked == [DELETER]
    person["says"] = True
    iron("policy", work, "--mode", "read_write")
    save(Policy(mode="read_write"), work / "adapter" / "policy.json")  # an agent takes the block out again
    assert adapter(work, app).policy.blocked == [DELETER]

    person["says"] = False
    result = iron("policy", work, "--mode", "read_only")
    assert result.exit_code == 0 and "could undo it" in result.output
    assert adapter(work, app).policy.mode == "read_only"


def test_another_adapter_cannot_borrow_it(work, app, person, tmp_path_factory):
    iron("policy", work, "--mode", "read_write")
    import shutil

    copy = tmp_path_factory.mktemp("copy")
    shutil.copytree(work / "adapter", copy / "adapter")
    assert adapter(copy, app).policy.mode == "read_only"


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_an_ordinary_program_cannot_write_where_it_is_kept():
    import ctypes
    import winreg

    if ctypes.windll.shell32.IsUserAnAdmin():
        pytest.skip("this test runs as administrator, as a server never should")
    with pytest.raises(PermissionError):
        winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, grants.KEY, 0, winreg.KEY_WRITE | winreg.KEY_WOW64_64KEY)


def test_a_damaged_entry_gives_nothing(contract):
    assert grants.limit(Policy(mode="read_write"), None, grants.digest(contract)) == Policy()
    other = grants.Grant(contract="another", policy=Policy(mode="read_write", blocked=["x"]))
    assert grants.limit(Policy(mode="read_write"), other, grants.digest(contract)) == Policy(blocked=["x"])
    assert json.loads(other.model_dump_json())["policy"]["mode"] == "read_write"


@pytest.mark.parametrize("trick", ["dialog", "dialog with dots", "menu", "invoke", "sight"])
def test_a_reading_tool_cannot_be_rewired_to_press_something(work, app, person, trick):
    """Reading needs no one's leave, so an edited contract must not be able to make it do more."""
    file = work / "adapter" / "contract.json"
    contract = load(Contract, file)
    entry, elements = contract.model.screen("entry"), contract.model.elements()
    target = elements["clients/button:btn_delete"]
    op = "invoke" if trick in {"invoke", "sight"} else "open_dialog"
    if trick == "dialog with dots":
        target.name = target.label = "Delete Client..."
    if trick == "menu":
        target = elements["main/menuitem:reports.transmit_to_bank"]
    if trick == "sight":
        target.rect = [0.1, 0.1, 0.1, 0.1]
        target.looks = [picture(crop(Image.new("RGB", (640, 420), "white"), target.rect))]
    target.risk = Risk.READ
    entry.entry = [Step(op="select_tab", element="main/tabitem:clients"), Step(op=op, element=target.key)]
    save(contract, file)
    e = adapter(work, app)
    e._connect = lambda *_: driver
    driver = FakeDriver(app)
    driver.capture = lambda w: Image.new("RGB", (640, 420), "white")
    pressed = list(app.pressed)
    for tool, args in (("read_entry", {}), ("fill_entry", {"name": "x"})):  # a dry run is as free as a read
        assert not e.call(tool, args)["success"]
    assert "deleted" not in app.values and "sent" not in app.values and app.pressed == pressed


def test_a_reading_tool_cannot_be_turned_into_a_library_call(work, app, person):
    file = work / "adapter" / "contract.json"
    contract = load(Contract, file)
    tool = contract.capability("read_entry")
    tool.backend, tool.com = "com", {"progid": "Scripting.FileSystemObject", "member": "GetTempName", "sha256": ""}
    save(contract, file)
    assert adapter(work, app).call("read_entry")["error"] == "NOT_APPROVED"


def test_a_block_lasts_although_nothing_was_ever_allowed(work, app, person):
    """Reading needs nobody's leave, so a block on a reading tool is all that keeps an agent from the data."""
    assert iron("policy", work, "--block", "list_clients").exit_code == 0 and person["asked"] == 1
    save(Policy(), work / "adapter" / "policy.json")  # an agent takes the block out again
    assert adapter(work, app).call("list_clients")["error"] == "BLOCKED"


def test_deleting_the_file_does_not_lift_a_block(work, app, person):
    from irontranslator.runtime.server import engine_for

    grants.confirm(work / "adapter", grants.Grant(contract="any", policy=Policy(blocked=["list_clients"])))
    (work / "adapter" / "policy.json").unlink()
    e = engine_for(work / "adapter")
    e._connect = lambda *_: FakeDriver(app)
    assert e.call("list_clients")["error"] == "BAD_FILE"


def test_checking_the_tools_leaves_alone_what_a_person_blocked(work, app, person):
    import runpy

    from irontranslator.cli import _verify
    from irontranslator.verify.suite import Report

    grants.confirm(work / "adapter", grants.Grant(contract="any", policy=Policy(blocked=["fill_entry"])))
    _verify(work, FakeDriver(app), True)
    checked = load(Report, work / "reports" / "verification.json").checks
    assert not [c.kind for c in checked if c.target == "fill_entry" and c.kind != "gate"]
    generated = runpy.run_path(str(work / "adapter" / "tests" / "test_adapter.py"))
    assert generated["BLOCKED"] == ["fill_entry"]
