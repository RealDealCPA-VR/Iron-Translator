import pytest
from conftest import explore, ledger

from irontranslator.drift.compare import carry_policy, compare, similarity
from irontranslator.drivers.fake import FakeDriver
from irontranslator.mapping.build import build_contract
from irontranslator.models import Policy
from irontranslator.runtime.engine import Engine


@pytest.fixture
def upgraded(contract):
    app = ledger(2)
    policy = Policy(mode="read_write", approved=["reports_transmit_to_bank", "clients_delete_client"])
    report, proposed = compare(contract, explore(app, "2.0"), policy=policy)
    return report, proposed, app, policy


def test_same_version_is_unchanged(contract):
    report, proposed = compare(contract, explore(ledger()))
    assert report.verdict == "unchanged" and not report.tools and not report.added
    assert proposed.fingerprint == contract.fingerprint


def test_similarity_separates_a_rename_from_a_different_field():
    assert similarity("txtName", "txtClientName") > 0.7 and similarity("Reports", "Reporting") > 0.7
    assert similarity("txtMemo", "txtEmail") < 0.3


def test_renames_are_healed_and_a_replaced_field_is_not(upgraded):
    report, *_ = upgraded
    status = {m.old: (m.status, m.new) for m in report.matches}
    assert status["entry/edit:txt_name"] == ("healed", "entry/edit:txt_client_name")
    assert status["entry/button:btn_save"] == ("healed", "entry/button:btn_save_client")
    assert status["entry/edit:txt_memo"][0] == "missing"
    assert "entry/edit:txt_email" in report.added


def test_tool_names_and_arguments_survive(contract, upgraded):
    report, proposed, app, _ = upgraded
    assert {c.id for c in contract.capabilities} <= {c.id for c in proposed.capabilities}
    inputs = proposed.capability("entry_save").input_schema["properties"]
    assert "name" in inputs and "email" in inputs and "memo" not in inputs
    assert report.verdict == "breaking"
    assert any(t.tool == "entry_save" and t.change == "inputs_removed" and t.detail == "memo" for t in report.tools)
    engine = Engine(proposed, Policy(mode="read_write"), connect=lambda *_: FakeDriver(app), settle=0.2)
    assert engine.call("entry_save", {"client_id": "NEW", "name": "New Co", "dry_run": False})["success"]
    assert app.tables["lvClients"][1][-1] == ["NEW", "New Co"]


def test_the_old_contract_refuses_to_guess_on_the_new_version(contract):
    engine = Engine(contract, Policy(mode="read_write"), connect=lambda *_: FakeDriver(ledger(2)), settle=0.2)
    assert engine.call("entry_save", {"name": "X", "dry_run": False})["error"] == "ELEMENT_NOT_FOUND"


def test_an_approval_ends_when_its_control_disappears(contract):
    app = ledger(2)
    build = app.build
    app.build = lambda a: (
        [*build(a)] if a.tab else [n if n.role != "Tab" else _without(n, "btnDelete") for n in build(a)]
    )
    policy = Policy(approved=["clients_delete_client"])
    report, proposed = compare(contract, explore(app, "2.0"), policy=policy)
    assert report.approvals_withdrawn == ["clients_delete_client"]
    assert carry_policy(policy, report, proposed).approved == []


def _without(node, automation_id):
    for n in node.walk():
        n.children = [c for c in n.children if c.automation_id != automation_id]
    return node


def test_an_approval_ends_when_its_control_is_rematched(contract):
    app = ledger(2)
    build = app.build

    def renamed(a):
        nodes = build(a)
        for n in (x for top in nodes for x in top.walk()):
            if n.automation_id == "btnDelete":
                n.name = "Delete Client Now"
        return nodes

    app.build = renamed
    policy = Policy(approved=["clients_delete_client"])
    report, proposed = compare(contract, explore(app, "2.0"), policy=policy)
    assert carry_policy(policy, report, proposed).approved == []


def test_a_change_in_risk_needs_review(contract):
    app = ledger()
    build = app.build

    def riskier(a):
        nodes = build(a)
        for n in (x for top in nodes for x in top.walk()):
            if n.automation_id == "btnSave":
                n.name = "Save and Send"
        return nodes

    app.build = riskier
    report, proposed = compare(contract, explore(app, "1.1"))
    assert next(m for m in report.matches if m.old == "entry/button:btn_save").status == "review"
    tool = proposed.capability("entry_save")
    assert tool is None or not tool.enabled


def test_confirming_a_doubtful_match(contract):
    report, proposed = compare(
        contract, explore(ledger(2), "2.0"), confirmed={"entry/edit:txt_memo": "entry/edit:txt_email"}
    )
    assert "memo" in proposed.capability("entry_save").input_schema["properties"]
    assert report.verdict == "compatible"


def test_a_dialog_that_would_not_open_is_called_out(contract):
    app = ledger()
    app.menus["File"]["Preferences..."] = lambda: None
    report, _ = compare(contract, explore(app))
    assert "Preferences" in report.notes[0] and report.notes[0] in report.markdown()


def test_rebased_contract_is_consistent(upgraded):
    _, proposed, *_ = upgraded
    keys = proposed.model.elements()
    assert all(s.element in keys for c in proposed.capabilities for s in c.steps if s.element)
    assert all(s.element in keys for x in proposed.model.screens for s in x.entry)
    assert build_contract(proposed.model).capabilities
