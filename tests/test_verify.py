import subprocess
import sys
from pathlib import Path

from irontranslator.adapter.generate import generate
from irontranslator.drivers.fake import FakeDriver
from irontranslator.errors import IronError
from irontranslator.models import Contract, Policy, load, save
from irontranslator.verify.suite import quarantine, verify


def run(contract, app, **kw):
    return verify(contract, lambda *_: FakeDriver(app), settle=0.2, **kw)


def test_everything_passes_and_nothing_changes(contract, app):
    values, rows = dict(app.values), list(app.tables["lvClients"][1])
    report = run(contract, app)
    assert report.ok, report.markdown()
    assert {c.kind for c in report.checks} == {"contract", "gate", "locate", "read", "dry_run"}
    assert app.values == values and app.tables["lvClients"][1] == rows


def test_round_trip_restores_fields(contract, app):
    app.values.update(txtClientId="KEEP", txtName="Keep Co", chkActive=True)
    report = run(contract, app, allow_writes=True)
    assert report.ok, report.markdown()
    assert (app.values["txtClientId"], app.values["txtName"], app.values["chkActive"]) == ("KEEP", "Keep Co", True)
    assert "Save" not in app.pressed


def test_reports_carry_no_data(contract, app):
    app.values["txtName"] = "PRIVATE"
    report = run(contract, app)
    assert "PRIVATE" not in report.model_dump_json() and "Acme" not in report.model_dump_json()


def test_a_broken_tool_is_switched_off_and_can_recover(contract, app):
    contract.model.elements()["entry/edit:txt_name"].automation_id = "wrong"
    off = quarantine(contract, run(contract, app))
    assert {"read_entry", "fill_entry", "entry_save"} <= set(off) and "list_clients" not in off
    contract.model.elements()["entry/edit:txt_name"].automation_id = "txtName"
    assert quarantine(contract, run(contract, app)) == []
    assert contract.capability("read_entry").enabled


def test_regenerating_keeps_the_operators_policy(contract, tmp_path):
    generate(contract, tmp_path)
    save(Policy(mode="read_write"), tmp_path / "policy.json")
    generate(contract, tmp_path)
    assert load(Policy, tmp_path / "policy.json").mode == "read_write"
    assert load(Contract, tmp_path / "contract.json") == contract
    compile((tmp_path / "server.py").read_text(), "server.py", "exec")


def test_a_field_with_its_own_format_is_not_a_broken_tool(contract, app):
    real = FakeDriver.set_value

    class Formatted(FakeDriver):
        def set_value(self, node, value):
            real(self, node, "$" + value if node.automation_id == "txtMemo" and value else value)

    report = verify(contract, lambda *_: Formatted(app), allow_writes=True, settle=0.2)
    assert report.ok, report.markdown()
    assert "memo accept only certain formats" in next(c.detail for c in report.checks if c.kind == "round_trip")


def test_only_the_check_that_failed_can_switch_a_tool_back_on(contract, app):
    real = FakeDriver.set_value

    class Stuck(FakeDriver):
        def set_value(self, node, value):
            if node.automation_id == "txtMemo":
                raise IronError("ACTION_FAILED", "no")
            real(self, node, value)

    failed = verify(contract, lambda *_: Stuck(app), allow_writes=True, settle=0.2)
    assert quarantine(contract, failed) == ["fill_entry"]
    quarantine(contract, run(contract, app))  # without writing, nothing has been shown
    assert not contract.capability("fill_entry").enabled
    quarantine(contract, run(contract, app, allow_writes=True))
    assert contract.capability("fill_entry").enabled


def test_a_command_comes_back_when_its_screen_does(contract, app):
    app.message("Smith, John", "Continue?")
    report = run(contract, app)
    assert "Smith" not in report.model_dump_json()
    assert "clients_delete_client" in quarantine(contract, report)
    app.dialogs.clear()
    assert quarantine(contract, run(contract, app)) == [] and contract.capability("clients_delete_client").enabled


def test_blocked_tools_are_left_alone(contract, app):
    report = run(contract, app, allow_writes=True, blocked=["fill_entry", "read_preferences"])
    assert report.ok and not {"fill_entry", "read_preferences"} & {c.target for c in report.checks if c.kind != "gate"}


def test_the_generated_checks_stay_in_their_folder(contract, tmp_path):
    """Without a pytest.ini of its own, pytest starts at a folder far above the adapter and walks through everything
    on the way. That took minutes."""
    (tmp_path / "conftest.py").write_text("raise RuntimeError('pytest looked outside the adapter')")
    command = [sys.executable, "-m", "pytest", "-q", str(generate(contract, tmp_path / "adapter"))]
    done = subprocess.run(command, cwd=Path(__file__).parent, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_button_with_new_wording_takes_only_its_own_tool(contract, app):
    build = app.build

    def renamed(a):
        nodes = build(a)
        for n in (n for top in nodes for n in top.walk()):
            n.name = {"Delete Client": "Delete Client (3)"}.get(n.name, n.name)
        return nodes

    app.build = renamed
    assert quarantine(contract, run(contract, app)) == ["clients_delete_client"]
    app.build = build
    assert quarantine(contract, run(contract, app)) == []
