import json
from datetime import datetime

import pytest

from irontranslator.drivers.fake import FakeDriver, button, edit
from irontranslator.errors import IronError
from irontranslator.models import Policy, save
from irontranslator.runtime.engine import Engine, _native


def engine(contract, app, **policy):
    return Engine(contract, Policy(**policy), connect=lambda *_: FakeDriver(app), settle=0.2)


def test_reads(contract, app):
    e = engine(contract, app)
    app.values["txtName"] = "Zed"
    assert e.call("read_entry")["fields"]["name"] == "Zed"
    page = e.call("list_clients", {"limit": 1})
    assert page["rows"] == [{"Client ID": "ACME", "Name": "Acme Hardware"}]
    assert (page["total"], page["has_more"]) == (2, True)


def test_dry_run_is_the_default_and_changes_nothing(contract, app):
    before = dict(app.values)
    result = engine(contract, app, mode="read_write").call("entry_save", {"client_id": "ZED"})
    assert result["dry_run"] and result["plan"] == [{"set": "client_id", "from": "", "to": "ZED"}, {"press": "Save"}]
    assert app.values == before and "Save" not in app.pressed


def test_read_only_refuses_writes(contract, app):
    result = engine(contract, app).call("entry_save", {"client_id": "ZED", "dry_run": False})
    assert result["error"] == "READ_ONLY" and "txtClientId" not in app.values


def test_write_and_status(contract, app):
    result = engine(contract, app, mode="read_write").call(
        "entry_save", {"client_id": "ZED", "name": "Zed Co", "active": True, "dry_run": False}
    )
    assert result["success"] and result["status_bar"] == "Saved ZED"
    assert app.tables["lvClients"][1][-1] == ["ZED", "Zed Co"]


def test_a_message_box_is_reported_and_dismissed(contract, app):
    e = engine(contract, app, mode="read_write")
    result = e.call("entry_save", {"client_id": "MUCH-TOO-LONG", "dry_run": False})
    assert result["messages"][0]["text"] == "Client ID must be 1 to 8 characters."
    assert not app.dialogs and e.call("list_clients")["total"] == 2


def test_destructive_tools_need_approval_even_when_writes_are_on(contract, app):
    e = engine(contract, app, mode="read_write")
    assert e.call("clients_delete_client", {"dry_run": False})["error"] == "NOT_APPROVED"
    assert "clients_delete_client" not in {c.id for c in e.visible()}
    approved = engine(contract, app, mode="read_write", approved=["clients_delete_client"])
    assert approved.call("clients_delete_client", {"dry_run": False})["success"] and app.values["deleted"]


def test_blocked_beats_approved(contract, app):
    e = engine(contract, app, mode="read_write", approved=["file_exit"], blocked=["file_exit"])
    assert e.call("file_exit", {"dry_run": False})["error"] == "BLOCKED" and app.running


def test_bad_arguments_are_named_without_repeating_them(contract, app):
    result = engine(contract, app).call("fill_entry", {"state": "secret-value", "nope": 1})
    assert result["error"] == "INVALID_ARGUMENTS" and "secret-value" not in json.dumps(result)


def test_readback_mismatch_stops_before_saving(contract, app):
    driver = FakeDriver(app)
    real = driver.set_value
    driver.set_value = lambda n, v: real(n, str(v)[:4])  # a field that cuts off what is typed
    e = Engine(contract, Policy(mode="read_write"), connect=lambda *_: driver, settle=0.2)
    result = e.call("entry_save", {"client_id": "TOOLONG", "dry_run": False})
    assert result["error"] == "READBACK_MISMATCH" and "Save" not in app.pressed


@pytest.mark.parametrize(
    ("title", "children", "error"),
    [
        ("Sign In", [], "SIGN_IN_REQUIRED"),
        ("Welcome", [edit("PIN", "pin", password=True)], "SIGN_IN_REQUIRED"),
        ("Update available", [], "BLOCKED_BY_WINDOW"),
    ],
)
def test_windows_in_the_way(contract, app, title, children, error):
    app.open(title, children)
    assert engine(contract, app).call("read_entry")["error"] == error


def test_dialogs_opened_for_a_call_are_closed(contract, app):
    assert engine(contract, app).call("read_preferences")["success"] and not app.dialogs


def test_password_fields_never_become_inputs(app):
    from conftest import explore

    from irontranslator.mapping.build import build_contract

    build = app.build
    app.build = lambda a: [*build(a), edit("Password", "txtPw", password=True), edit("User", "txtUser")]
    contract = build_contract(explore(app))
    inputs = {p for c in contract.capabilities for p in c.input_schema.get("properties", {})}
    assert "user" in inputs and "password" not in inputs


def test_a_new_program_version_refuses_writes_but_allows_reads(contract, app, monkeypatch):
    e = engine(contract, app, mode="read_write")
    monkeypatch.setattr(e, "version_note", lambda exe: "The application is now version 2.")
    assert e.call("entry_save", {"client_id": "A", "dry_run": False})["error"] == "VERSION_CHANGED"
    assert e.call("read_entry")["warning"].startswith("The application is now")


def test_audit_holds_field_names_not_values(contract, app, tmp_path):
    log = tmp_path / "audit.jsonl"
    e = Engine(contract, Policy(mode="read_write"), audit=log, connect=lambda *_: FakeDriver(app), settle=0.2)
    e.call("entry_save", {"client_id": "PRIVATE", "dry_run": False})
    entry = json.loads(log.read_text())
    assert entry["fields"] == ["client_id"] and entry["success"] and "PRIVATE" not in log.read_text()


def test_policy_file_changes_apply_at_once(contract, app, tmp_path):
    path = save(Policy(), tmp_path / "policy.json")
    e = Engine(contract, path, connect=lambda *_: FakeDriver(app), settle=0.2)
    call = {"client_id": "A", "dry_run": False}
    assert e.call("fill_entry", call)["error"] == "READ_ONLY"
    for _ in range(20):  # saves this close together can carry the same timestamp
        save(Policy(mode="read_write"), path)
        assert e.call("fill_entry", {**call, "dry_run": True})["success"]
        save(Policy(), path)
        assert e.call("fill_entry", call)["error"] == "READ_ONLY"


@pytest.mark.parametrize("damage", [lambda p: p.unlink(), lambda p: p.write_text("{ not json")])
def test_a_missing_or_damaged_policy_stops_everything(contract, app, tmp_path, damage):
    path = save(Policy(mode="read_write"), tmp_path / "policy.json")
    e = Engine(contract, path, connect=lambda *_: FakeDriver(app), settle=0.2)
    damage(path)
    result = e.call("fill_entry", {"client_id": "A", "dry_run": False})
    assert not result["success"] and "txtClientId" not in app.values, result


SAVE = {"client_id": "A", "dry_run": False}


def test_a_slow_refusal_is_still_reported(contract, app):
    """The program answers only once it has finished working, however long that takes."""
    message = app.message
    app.message = lambda *a: setattr(app, "finish", lambda: bool(message(*a)) or setattr(app, "finish", bool) or True)
    result = engine(contract, app, mode="read_write").call("entry_save", {**SAVE, "client_id": "MUCH-TOO-LONG"})
    assert result["messages"][0]["text"] == "Client ID must be 1 to 8 characters."


def test_an_unfinished_save_is_neither_a_success_nor_a_plain_failure(contract, app):
    app.finish = lambda: False
    result = engine(contract, app, mode="read_write").call("entry_save", SAVE)
    assert result["error"] == "OUTCOME_UNKNOWN" and "Do not repeat" in result["remediation"]
    assert app.pressed.count("Save") == 1


@pytest.mark.parametrize("choices", [["Send"], ["Yes", "No"], []])
def test_only_an_acknowledgement_is_pressed_for_the_caller(contract, app, choices):
    app.message = lambda *_: app.open("Next", [button(c, c, lambda: None) for c in choices])
    result = engine(contract, app, mode="read_write").call("entry_save", {**SAVE, "client_id": "MUCH-TOO-LONG"})
    assert "left_open" in result["messages"][0] and app.pressed[-1] == "Save" and len(app.dialogs) == 1


def test_a_question_is_not_answered_by_closing_the_window_beneath_it(contract, app):
    def preferences():
        ok = button("OK", "btnOk", lambda: app.open("Sure?", [button(b, b, lambda: None) for b in ("Yes", "No")]))
        app.open("Preferences", [edit("Company:", "txtCompany"), ok])

    app.menus["File"]["Preferences..."] = preferences
    result = engine(contract, app, mode="read_write").call("preferences_ok", {"company": "X", "dry_run": False})
    assert result["messages"][0]["title"] == "Sure?" and [t for _, t, _ in app.dialogs] == ["Preferences", "Sure?"]


def test_numbers_match_whatever_their_type(contract, app):
    driver = FakeDriver(app)
    driver.get_value = lambda n: 5.0
    field = contract.capability("fill_entry").input_schema["properties"]["name"]
    field["type"] = "number"
    e = Engine(contract, Policy(mode="read_write"), connect=lambda *_: driver, settle=0.2)
    assert e.call("fill_entry", {"name": 5, "dry_run": False})["success"]


def test_dates_never_reach_com_as_text():
    assert _native("2026-03-04", {"format": "date-time"}) == datetime(2026, 3, 4)
    assert _native("2026-03-04", {}) == "2026-03-04"
    with pytest.raises(IronError, match="2026-01-31"):
        _native("03/04/2026", {"format": "date-time"})


def test_status_explains_a_damaged_policy(contract, app, tmp_path):
    path = tmp_path / "policy.json"
    path.write_text('{"mode": "readwrite"}')
    status = Engine(contract, path, connect=lambda *_: FakeDriver(app), settle=0.2).status()
    assert status["error"] == "BAD_FILE" and "mode" in status["message"]
