import pytest
from conftest import explore, ledger

from irontranslator.drift.compare import carry_policy, compare, similarity
from irontranslator.drivers.base import Node
from irontranslator.drivers.fake import FakeApp, FakeDriver, button, edit
from irontranslator.mapping.build import build_contract
from irontranslator.models import Policy, Risk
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
    assert proposed.capabilities == contract.capabilities and proposed.model.elements() == contract.model.elements()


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
    policy = Policy(approved=["clients_delete_client"])
    report, proposed = compare(contract, _without_delete(), policy=policy)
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


def test_a_change_in_risk_must_be_settled(contract):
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
    assert report.verdict == "needs_review" and not proposed.capability("entry_save").enabled
    assert [t.change for t in report.tools if t.tool == "entry_save"] == ["unsettled", "relocated"]

    old = "entry/button:btn_save"
    _, same = compare(contract, explore(app, "1.1"), confirmed={old: old})
    assert same.capability("entry_save").enabled and same.capability("entry_save").risk == "external"
    report, gone = compare(contract, explore(app, "1.1"), confirmed={old: ""})
    assert gone.capability("entry_save") is None and report.verdict == "breaking"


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


def test_a_risk_raised_by_enrichment_survives_an_update(contract):
    save = contract.capability("entry_save")
    save.risk, save.description = Risk.EXTERNAL, "Files the client with the state."
    proposed = compare(contract, explore(ledger(2), "2.0"))[1].capability("entry_save")
    assert (proposed.risk, proposed.description) == (Risk.EXTERNAL, "Files the client with the state.")


def test_an_approval_ends_when_any_control_of_the_tool_is_rematched(contract):
    """The button is the same, but one of the fields it submits is now a different-looking one."""
    contract.capability("entry_save").risk = Risk.EXTERNAL
    app = ledger()
    build = app.build
    app.build = lambda a: [_renamed(n, "txtMemo", "txtMemoText") for n in build(a)]
    report, _ = compare(contract, explore(app, "1.1"), policy=Policy(approved=["entry_save"]))
    assert report.approvals_withdrawn == ["entry_save"]


def _renamed(node, old, new):
    for n in node.walk():
        if n.automation_id == old:
            n.automation_id = new
    return node


def test_a_choice_that_is_gone_is_breaking(contract):
    app = ledger()
    build = app.build

    def fewer(a):
        nodes = build(a)
        for n in (x for top in nodes for x in top.walk()):
            if n.role == "ComboBox":
                n.ref = ["CA"]
        return nodes

    app.build = fewer
    report, _ = compare(contract, explore(app, "1.1"))
    assert report.verdict == "breaking" and any(t.change == "inputs_changed" for t in report.tools)


def test_an_input_name_is_never_given_to_another_field(contract):
    app = ledger(2)
    build = app.build

    def reused(a):
        nodes = build(a)
        for n in (x for top in nodes for x in top.walk()):
            if n.automation_id == "txtEmail":
                n.name, n.automation_id, n.role = "Memo:", "other", "Document"
        return nodes

    app.build = reused
    _, proposed = compare(contract, explore(app, "2.0"))
    inputs = proposed.capability("entry_save").input_schema["properties"]
    assert "memo" not in inputs and "memo_2" in inputs


def test_a_blocked_tool_that_disappears_is_called_out(contract):
    report, _ = compare(contract, _without_delete(), policy=Policy(blocked=["clients_delete_client"]))
    assert any("clients_delete_client" in n for n in report.notes)


def _without_delete():
    app = ledger(2)
    build = app.build
    app.build = lambda a: [_without(n, "btnDelete") for n in build(a)]
    return explore(app, "2.0")


def dialogs(*parts):
    """The ledger, with these dialogs in its File menu: (menu text, controls)."""
    app = ledger()
    for text, *controls in parts:
        app.menus["File"][text] = lambda t=text, c=controls: app.open(t.strip("."), list(c))
    return app


def press(name, automation_id):
    return button(name, automation_id, lambda: None)


def approved(tool, before, after):
    policy = Policy(approved=[tool])
    contract = build_contract(explore(before))
    assert contract.capability(tool), [c.id for c in contract.capabilities]
    report, proposed = compare(contract, explore(after, "2.0"), policy=policy)
    return report, proposed, tool in carry_policy(policy, report, proposed).approved


def test_an_approval_does_not_follow_a_button_to_another_dialog():
    before = dialogs(("Edit Draft...", edit("Note:", "txtNote"), press("Delete", "btnDelete")))
    after = dialogs(("Edit Client Master...", edit("Owner:", "txtOwner"), press("Delete", "btnDelete")))
    assert not approved("edit_draft_delete", before, after)[2]


def test_an_approval_does_not_follow_a_command_to_another_menu(contract):
    before, after = ledger(), ledger()
    before.menus = {**before.menus, "Client": {"Delete": lambda: None}}
    after.menus = {**after.menus, "Client Database": {"Delete": lambda: None}}
    assert not approved("client_delete", before, after)[2]


def test_an_approval_ends_when_the_way_to_the_screen_changes():
    controls = edit("Batch:", "txtBatch"), press("Purge", "btnPurge")
    before, after = dialogs(("Edit Draft Batch...", *controls)), dialogs(("Edit Final Batch...", *controls))
    assert not approved("edit_draft_batch_purge", before, after)[2]


def test_identical_buttons_that_changed_places_must_be_settled():
    def two(n):
        app = ledger()
        build = app.build
        rows = [Node("Button", "Void", patterns={"invoke"}, rect=(10, 40 * i, 60, 20)) for i in range(3)]
        app.build = lambda a: [*build(a), *rows[3 - n :]]
        return app

    report, _, kept = approved("ledger_void", two(2), two(3))
    assert report.verdict != "unchanged" and not kept


def test_a_raised_risk_survives_a_field_being_added(contract):
    app = ledger()
    app.menus["File"]["Post Batch..."] = lambda: app.open("Post Batch", [press("Post", "btnPost")])
    contract = build_contract(explore(app))
    tool = contract.capability("post_batch_post")
    tool.risk = Risk.EXTERNAL
    after = dialogs(("Post Batch...", edit("Memo:", "txtMemo"), press("Post", "btnPost")))
    proposed = compare(contract, explore(after, "2.0"))[1].capability("post_batch_post")
    assert (tool.kind, proposed.kind, proposed.risk) == ("command", "submit", Risk.EXTERNAL)


def test_two_fields_never_share_one_input():
    before = dialogs(
        ("Payer...", edit("Name:", "txtPayer"), press("Save", "btnSavePayer")),
        ("Payee...", edit("Name:", "txtPayee"), press("Save", "btnSavePayee")),
    )
    after = dialogs(("Payer...", edit("Name:", "txtPayer"), edit("Name:", "txtPayee"), press("Save", "btnSavePayer")))
    contract = build_contract(explore(before))
    tool = compare(contract, explore(after, "2.0"))[1].capability("payer_save")
    params = [s.param for s in tool.steps if s.op == "set"]
    assert sorted(params) == ["name", "name_2"] and set(params) < set(tool.input_schema["properties"])


def test_a_new_menu_item_leaves_the_others_alone():
    def program(*new):
        app = ledger()
        app.menus = {"File": {**{n: lambda: None for n in new}, "Refresh List": lambda: None, "Exit": lambda: None}}
        return app

    policy = Policy(approved=["file_exit"])
    report, _ = compare(build_contract(explore(program())), explore(program("Import"), "2.0"), policy=policy)
    assert report.verdict == "compatible" and report.approvals_withdrawn == []
    report, _ = compare(build_contract(explore(program())), explore(program("1 C:\\smith.tax")))
    assert report.verdict == "unchanged"


def form(*labels):
    """Fields with neither a name nor an id, known by the text beside them."""

    def build(app):
        rows = [
            [Node("Text", t, rect=(10, 40 * i, 80, 20)), Node("Edit", patterns={"value"}, rect=(100, 40 * i, 100, 20))]
            for i, t in enumerate(labels, 1)
        ]
        return [*sum(rows, []), button("Save", "", lambda: None)]

    return FakeApp("Form", build, {})


def test_a_new_field_leaves_labelled_ones_alone():
    old = build_contract(explore(form("Client", "City", "Zip")))
    report, _ = compare(old, explore(form("Client", "Address", "City", "Zip"), "2.0"))
    assert report.verdict == "compatible"
    # but where two fields share a label, only their place tells them apart
    old = build_contract(explore(form("Amount", "Amount")))
    report, _ = compare(old, explore(form("Amount", "Amount", "Amount"), "2.0"))
    assert report.verdict == "needs_review"
