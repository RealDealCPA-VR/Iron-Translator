import pytest
from conftest import explore, ledger

from irontranslator.drivers.base import Node
from irontranslator.drivers.fake import FakeDriver, button, edit
from irontranslator.errors import IronError
from irontranslator.explore.crawler import Explorer
from irontranslator.identify import flatten, resolve, slug
from irontranslator.mapping.build import build_contract
from irontranslator.models import AppIdentity, Element


def test_maps_tabs_menus_and_dialogs(app):
    model = explore(app)
    assert [(s.id, s.kind) for s in model.screens] == [
        ("main", "main"),
        ("clients", "tab"),
        ("entry", "tab"),
        ("preferences", "dialog"),
    ]
    assert [e.param for e in model.screen("entry").elements if e.param] == [
        "client_id",
        "name",
        "state",
        "memo",
        "active",
    ]
    assert model.elements()["entry/combobox:cbo_state"].options == ["CA", "NY"]


@pytest.mark.parametrize("tab", [0, 1])
def test_the_map_does_not_depend_on_the_tab_the_user_left_open(app, tab):
    app.tab = tab
    assert explore(app).screen("clients").elements[0].columns == ["Client ID", "Name"]
    assert app.tab == tab  # and it goes back there


def test_presses_nothing_risky(app):
    explore(app)
    assert app.pressed == ["Preferences"]
    assert app.running and not app.dialogs
    assert "deleted" not in app.values and "sent" not in app.values


def test_records_structure_but_no_data(app):
    app.values.update(txtName="SECRET NAME", txtClientId="S-999")
    text = explore(app).model_dump_json()
    for private in ("SECRET NAME", "S-999", "Acme", "Bolt", "Smith"):
        assert private not in text


def test_a_field_named_by_its_own_value_is_not_recorded():
    app = ledger()
    build = app.build
    app.build = lambda a: [*build(a), Node("Edit", "123-45-6789", "txtSsn", patterns={"value"})]
    app.values["txtSsn"] = "123-45-6789"
    model = explore(app)
    assert "123-45-6789" not in model.model_dump_json()
    assert model.elements()["main/edit:txt_ssn"].param == "ssn"


def test_open_dialog_stops_exploration(app):
    app.message("Update available", "Install now?")
    with pytest.raises(IronError) as e:
        explore(app)
    assert e.value.name == "BLOCKED_BY_WINDOW"


def test_resolve_never_guesses():
    root = Node("Window", children=[Node("Button", "Go", "a"), Node("Button", "Go", "b")])
    assert (
        resolve(Element(key="k", screen="main", role="Button", name="Go", automation_id="b"), root).automation_id == "b"
    )
    for element, error in [
        (Element(key="k", screen="main", role="Button", name="Go", automation_id="c"), "ELEMENT_NOT_FOUND"),
        (Element(key="k", screen="main", role="Button", name="Go"), "ELEMENT_AMBIGUOUS"),
    ]:
        with pytest.raises(IronError) as e:
            resolve(element, root)
        assert e.value.name == error


def test_a_reused_win32_control_number_is_not_the_same_control():
    root = Node("Window", children=[Node("Button", "Delete", "102")])
    with pytest.raises(IronError):
        resolve(Element(key="k", screen="main", role="Button", name="Save", automation_id="102"), root)


def test_unnamed_fields_take_the_label_beside_them():
    root = Node(
        "Window", children=[Node("Text", "Phone:", rect=(10, 10, 60, 20)), Node("Edit", rect=(80, 10, 100, 20))]
    )
    assert flatten(root)[0].label == "Phone"


def test_a_text_labels_only_the_nearest_field():
    root = Node(
        "Window",
        children=[
            Node("Text", "Name:", rect=(10, 10, 40, 16)),
            Node("Edit", automation_id="a", rect=(60, 10, 100, 20)),
            Node("ComboBox", automation_id="b", rect=(170, 10, 100, 20)),
        ],
    )
    assert [f.label for f in flatten(root)] == ["Name", ""]


def test_a_tab_caption_is_not_a_label():
    tab = Node(
        "TabItem",
        "Orders",
        children=[Node("Text", "Orders", rect=(10, 0, 40, 16)), Node("List", rect=(10, 20, 90, 90))],
    )
    assert [f.label for f in flatten(Node("Window", children=[tab]))] == ["Orders", ""]


def test_names_survive_any_alphabet():
    assert slug("R\u00e9sum\u00e9") == "resume" and slug("\u4fdd\u5b58") == "u4fddu5b58"


def test_a_command_on_the_menu_bar_is_mapped_and_not_pressed(app):
    app.menus["Send Now"] = lambda: app.values.update(sent=True)
    contract = build_contract(explore(app))
    assert contract.capability("send_now").risk == "external" and "sent" not in app.values


def test_a_radio_button_can_only_be_chosen(app):
    build = app.build
    app.build = lambda a: [*build(a), Node("RadioButton", "Cash", "rbCash", patterns={"select"})]
    contract = build_contract(explore(app))
    fill = next(c for c in contract.capabilities if c.kind == "fill" and "cash" in c.input_schema["properties"])
    assert fill.input_schema["properties"]["cash"]["enum"] == [True]


def test_no_client_names_from_titles_or_recent_files(app):
    app.menus["File"]["&1 C:\\Clients\\Jones, Mary 2024.tax"] = lambda: None
    app.menus["File"]["2 Kowalski return"] = lambda: None
    app.menus["File"]["Properties..."] = lambda: app.open(
        "Properties for Smith, John 123-45-6789", [edit("Note:", "n")]
    )
    model = explore(app)
    text = build_contract(model).model_dump_json()
    assert not [w for w in ("Smith", "Jones", "Kowalski", "6789") if w in text]
    assert model.screen("properties").title == "Properties"
    assert any("2 menu item(s)" in n for n in model.notes)


def test_a_dialogs_ok_is_as_risky_as_the_command_that_opened_it(app):
    def ask(title):
        return lambda: app.open(title, [edit("Password hint:", "h"), button("OK", "ok", lambda: None)])

    app.menus["File"]["Reconcile..."] = ask("Reconcile")  # what it does is not clear
    app.menus["File"]["View Batch..."] = ask("Transmit Batch")  # and here only the window says so
    app.menus["File"]["Options..."] = ask("Options")
    contract = build_contract(explore(app))
    risk = {c.id: str(c.risk) for c in contract.capabilities if c.id.endswith("_ok")}
    assert risk == {
        "preferences_ok": "write",
        "reconcile_ok": "unknown",
        "view_batch_ok": "external",
        "options_ok": "write",
    }


def test_the_menu_item_with_dots_is_never_confused_with_the_one_without(app):
    app.menus["File"]["Recalculate"] = lambda: app.values.update(recalculated=True)
    app.menus["File"]["Recalculate..."] = lambda: app.open("Recalculate", [edit("From:", "from")])
    contract = build_contract(explore(app))
    assert "recalculated" not in app.values and contract.model.screen("recalculate")
    assert len([k for k in contract.model.elements() if "recalculate" in k]) == 3


def test_a_button_whose_wording_changed_is_not_the_same_button():
    root = Node("Window", children=[Node("Button", "Void Client", "btnSave")])
    with pytest.raises(IronError):
        resolve(Element(key="k", screen="main", role="Button", name="Save", automation_id="btnSave"), root)


def test_a_submenu_may_share_its_name_with_a_command(app):
    app.menus = {"Print": {"Summary": lambda: None}, "Print...": lambda: None, "Recent...": {"Undo": lambda: None}}
    keys = explore(app).elements().keys()
    assert {"main/menuitem:print.summary", "main/menuitem:recent.undo"} <= keys


def test_two_alike_windows_do_not_lose_the_map(app):
    class Two(FakeDriver):
        def windows(self):
            first, *rest = super().windows()
            return [first, Node("Window", "Other", "main", enabled=first.enabled, handle=1, rect=first.rect), *rest]

    model = Explorer(Two(app), AppIdentity(name="Ledger", exe="ledger.exe"), settle=0.2).run()
    assert {"main", "clients", "entry"} <= {s.id for s in model.screens}
    assert any(s["reason"] == "ELEMENT_AMBIGUOUS" for s in model.skipped)


@pytest.mark.parametrize(
    ("title", "risk"),
    [
        ("Preferences - Transfer Co", "write"),  # a client's name says nothing about what OK does
        ("Preferences for Transfer Co", "write"),
        ("Preferences Transmit", "external"),
        ("Transmit Batch", "external"),
    ],
)
def test_only_a_dialogs_own_title_counts_as_a_risk(app, title, risk):
    app.menus["File"]["Preferences..."] = lambda: app.open(title, [edit("Company:", "c"), button("OK", "ok", print)])
    assert explore(app).elements()["preferences/button:ok"].risk == risk


def test_a_tab_may_count_what_is_on_it():
    tab = Element(key="k", screen="main", role="TabItem", name="Clients (3)", label="Clients (3)", automation_id="tabC")
    assert resolve(tab, Node("Window", children=[Node("TabItem", "Clients (4)", "tabC")])).name == "Clients (4)"


def test_a_tree_is_let_go_as_soon_as_it_is_read():
    """Letting go of a control can take a minute while its program does not answer. Waiting for Python's garbage
    collector would make that happen at any later moment: during a freeze, say."""
    import gc
    import weakref

    field = Node("Edit", "Amount")
    root = Node("Window", "Ledger", children=[Node("Pane", children=[field, Node("Text", "Amount")])])
    gc.disable()
    try:
        flatten(root)
        held = weakref.ref(field)
        del field, root
        assert held() is None
    finally:
        gc.enable()
