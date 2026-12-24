import sys
from pathlib import Path

import pytest

from irontranslator.drivers.base import Node
from irontranslator.drivers.fake import FakeApp, FakeDriver, button, check, combo, edit, table
from irontranslator.explore.crawler import Explorer
from irontranslator.mapping.build import build_contract
from irontranslator.models import AppIdentity
from irontranslator.runtime import grants
from irontranslator.runtime.engine import Engine

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "examples" / "legacy_ledger"))


def ledger(version: int = 1) -> FakeApp:
    """The example application, in memory."""
    new = version == 2

    def build(app: FakeApp) -> list[Node]:
        clients = [table("lvClients"), button("Delete Client", "btnDelete", lambda: app.values.update(deleted=True))]
        entry = [
            edit("Client ID:", "txtClientId"),
            edit("Client Name:", "txtClientName") if new else edit("Name:", "txtName"),
            combo("State:", "cboState", ["CA", "NY"]),
            edit("Email:", "txtEmail") if new else edit("Memo:", "txtMemo"),
            check("Active", "chkActive"),
            button("Save Client", "btnSaveClient", save) if new else button("Save", "btnSave", save),
        ]
        page = Node(
            "Pane",
            ["Clients", "Entry"][app.tab],
            ["tabClients", "tabEntry"][app.tab],
            children=[clients, entry][app.tab],
        )
        items = [Node("TabItem", t, patterns={"select"}, ref=i) for i, t in enumerate(["Clients", "Entry"])]
        return [
            Node("Tab", "", "tabs", children=[page, *items]),
            Node("StatusBar", children=[Node("Text", app.values.get("status", "Ready"))]),
        ]

    def save() -> None:
        client = app.values.get("txtClientId", "")
        if not 0 < len(client) <= 8:
            app.message("Validation", "Client ID must be 1 to 8 characters.")
            return
        app.tables["lvClients"][1].append([client, app.values.get("txtClientName" if new else "txtName", "")])
        app.values["status"] = f"Saved {client}"

    def preferences() -> None:
        app.open(
            "Preferences",
            [
                edit("Company:", "txtCompany"),
                button("OK", "btnOk", lambda: app.dialogs.pop()),
                button("Cancel", "btnCancel", lambda: app.dialogs.pop()),
            ],
        )

    menus = {
        "File": {"Preferences...": preferences, "Exit": lambda: setattr(app, "running", False)},
        "Reporting" if new else "Reports": {"Transmit to Bank": lambda: app.values.update(sent=True)},
    }
    app = FakeApp("Smith, John - Ledger", build, menus, {"cboState": "CA"})
    app.tables["lvClients"] = (["Client ID", "Name"], [["ACME", "Acme Hardware"], ["BOLT", "Bolt Freight"]])
    return app


def explore(app: FakeApp, version: str = "1.0"):
    identity = AppIdentity(name="Ledger", exe="ledger.exe", product="Ledger", version=version, sha256=version)
    return Explorer(FakeDriver(app), identity, settle=0.2).run()


@pytest.fixture
def app():
    return ledger()


@pytest.fixture
def contract(app):
    return build_contract(explore(app))


class Agent(Engine):
    """An engine called by an agent that looks at the window it is shown, and then names it."""

    def call(self, name, arguments=None):
        result = super().call(name, arguments)
        if result.get("error") == "WINDOW_NOT_CONFIRMED" and "expected_window" not in arguments:
            return super().call(name, {**arguments, "expected_window": result["context"]["window"]})
        return result


@pytest.fixture
def person(monkeypatch):
    """Someone at the computer, who says yes unless `person["says"]` is False. Nothing reaches the real registry."""
    given = {"says": True, "asked": 0}

    def confirm(folder, grant):
        given["asked"] += 1
        if given["says"]:
            given[folder.resolve()] = grant
        return given["says"]

    monkeypatch.setattr(grants, "confirm", confirm)
    monkeypatch.setattr(grants, "read", lambda folder: given.get(folder.resolve()))
    return given
