"""The Claude features, against a stand-in for the API. No request leaves the machine."""

import json

import httpx2
import pytest
from PIL import Image, ImageDraw

anthropic = pytest.importorskip("anthropic")

from irontranslator.drivers.fake import FakeDriver  # noqa: E402
from irontranslator.explore.vision import SeenControl, add_controls, explore_with_claude  # noqa: E402
from irontranslator.mapping.build import build_contract  # noqa: E402
from irontranslator.mapping.enrich import Reply, ToolText, apply  # noqa: E402
from irontranslator.models import Policy, Risk  # noqa: E402
from irontranslator.pixels import picture as look  # noqa: E402
from irontranslator.pixels import same_picture  # noqa: E402
from irontranslator.runtime.engine import Engine  # noqa: E402


def picture(shift=0, tab=False):

    image = Image.new("RGB", (640, 420), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((100 + shift, 100, 180 + shift, 130), fill="navy")
    draw.line((110 + shift, 105, 170 + shift, 125), fill="white", width=4)
    if tab:
        draw.polygon([(12, 30), (35, 12), (58, 30)], fill="green")
    return image


def scripted(sent, *turns):
    """A client that answers with these turns, and keeps what it was sent."""

    def reply(request):
        sent.append(json.loads(request.content))
        content, stop = turns[len(sent) - 1]
        return httpx2.Response(
            200,
            json={
                "id": "m",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-6",
                "content": content,
                "stop_reason": stop,
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    return anthropic.Anthropic(api_key="test", http_client=httpx2.Client(transport=httpx2.MockTransport(reply)))


def use(name, **arguments):
    block = {"type": "tool_use", "id": f"t_{name}", "name": name, "input": arguments}
    return [block if name == "record_controls" else {**block, "toolset_name": "computer"}], "tool_use"


def say(text):
    return [{"type": "text", "text": text}], "end_turn"


def button(label, *box):
    return {"label": label, "kind": "button", "box": list(box)}


def test_vision_loop(app):
    from conftest import explore

    sent = []
    seen = [
        button("Post Batch", 100, 100, 180, 130),
        {"label": "Ledger grid", "kind": "data", "box": [0, 200, 600, 400]},
        button("Off screen", 9000, 1, 9100, 20),
    ]
    client = scripted(sent, use("screenshot"), use("record_controls", controls=seen), say("A ledger."))
    model = explore(app)
    driver = FakeDriver(app)
    driver.capture = lambda w: picture()
    assert explore_with_claude(driver, model, client=client) == "A ledger."

    toolset = next(t for t in sent[0]["tools"] if t.get("type") == "computer_toolset_20260801")
    assert all(not toolset["configs"][m]["enabled"] for m in ("left_click", "type", "key"))
    assert sent[1]["messages"][-1]["content"][0]["content"][-1]["type"] == "image"
    element = model.elements()["main/vision:post_batch"]
    assert element.looks and "main/vision:off_screen" not in model.elements()
    assert any("Ledger grid" in n for n in model.notes)

    contract = build_contract(model)
    tool = next(c for c in contract.capabilities if c.backend == "vision")
    call = {"dry_run": False}
    make = lambda **p: Engine(contract, Policy(mode="read_write", **p), connect=lambda *_: driver, settle=0.1)  # noqa: E731
    assert make().call(tool.id, call)["error"] == "NOT_APPROVED"
    assert make(approved=[tool.id]).call(tool.id, call)["success"] and app.pressed[-1].startswith("click:0.22")
    driver.capture = lambda w: picture(shift=40)  # the button moved: refuse to click whatever is there now
    before = list(app.pressed)
    assert make(approved=[tool.id]).call(tool.id, call)["error"] == "ELEMENT_NOT_FOUND" and app.pressed == before


def test_a_click_becomes_a_step_that_can_be_repeated(app):
    from conftest import explore

    view = {"shift": 0}
    driver = FakeDriver(app)
    driver.capture = lambda w: picture(view["shift"], tab=True)
    real = driver.click_at

    def click(window, fx, fy):
        real(window, fx, fy)
        if fy < 0.1:  # the self-drawn tab
            view["shift"] = 200

    driver.click_at = click
    sent, asked = [], []
    client = scripted(
        sent,
        use("screenshot"),
        use("left_click", coordinate=[30, 20]),  # refused: not recorded yet
        use("record_controls", controls=[button("Journal", 10, 10, 60, 34)]),
        use("left_click", coordinate=[30, 20]),
        use("screenshot"),
        use("record_controls", controls=[button("Post", 300, 100, 380, 130)]),
        say("Two views."),
    )
    model = explore(app)
    explore_with_claude(driver, model, lambda what: asked.append(what) or True, client=client)
    assert asked[-1] == "click 'Journal'" and len(app.pressed) == 2  # Preferences..., then one click
    screen = model.screens[-1]
    assert screen.title == "Journal" and [s.op for s in screen.entry] == ["invoke"]

    contract = build_contract(model)
    tool = next(c for c in contract.capabilities if c.screen == screen.id)
    assert "first clicks journal" in tool.description
    view["shift"] = 0  # the person went back to the first view
    engine = Engine(contract, Policy(mode="read_write", approved=[tool.id]), connect=lambda *_: driver, settle=0.1)
    assert engine.call(tool.id, {"dry_run": False})["success"]
    assert app.pressed[-2:] == ["click:0.05,0.05", "click:0.53,0.27"]

    from irontranslator.drift.compare import compare

    report, proposed = compare(contract, explore(app))
    assert proposed.capability(tool.id).steps == tool.steps and "known only by sight" in report.notes[0]


def test_a_picture_tells_one_word_from_another_but_ignores_shading():

    def drawn(word, face=225):
        image = Image.new("RGB", (80, 26), (face,) * 3)
        ImageDraw.Draw(image).text((20, 7), word, fill="black")
        return look(image)

    words = ["Post", "Send", "Print", "Void", "Undo", "Pay", "Buy", "Post 1", "Post 2"]
    assert all(same_picture(drawn(a), drawn(b)) == (a == b) for a in words for b in words)
    assert same_picture(drawn("Post"), drawn("Post", face=240))


def test_sight_only_fields_are_not_automated(app):
    from conftest import explore

    model = explore(app)
    assert (
        add_controls(
            model, model.screens[0], picture(), 1.0, [SeenControl(label="Amt", kind="field", box=[1, 1, 50, 20])]
        )
        == []
    )


def test_enrichment_can_raise_risk_but_not_lower_it(contract):
    raised = apply(
        contract,
        Reply(
            tools=[
                ToolText(id="clients_delete_client", title="t", description="d", risk=Risk.READ),
                ToolText(id="entry_save", title="Save client", description="d", risk=Risk.EXTERNAL),
                ToolText(id="made_up", title="t", description="d", risk=Risk.READ),
            ]
        ),
    )
    assert raised == ["entry_save"]
    assert contract.capability("clients_delete_client").risk is Risk.DESTRUCTIVE
    assert contract.capability("made_up") is None


TABS = ("Clients", "Payroll")


def drawn(tab):
    """Two self-drawn tabs, the open one underlined, above a button that says something else on each."""
    image = Image.new("RGB", (600, 400), "white")
    pen = ImageDraw.Draw(image)
    for i, text in enumerate(TABS):
        pen.text((20 + 100 * i, 14), text, "black")
    pen.rectangle((14 + 100 * tab, 32, 70 + 100 * tab, 34), "black")
    pen.text((20, 104), ["Next", "Submit"][tab], "black")
    return image


def test_a_tab_is_known_open_and_closed_but_a_button_only_as_it_was(app):
    from conftest import explore

    view = {"tab": 0}
    driver = FakeDriver(app)
    driver.capture = lambda w: drawn(view["tab"])

    def click(window, fx, fy):
        app.pressed.append(f"{fx:.2f},{fy:.2f}")
        view["tab"] = int(fx > 0.15) if fy < 0.1 else 1

    driver.click_at = click
    tabs = [{"label": t, "kind": "tab", "box": [10 + 100 * i, 10, 80 + 100 * i, 36]} for i, t in enumerate(TABS)]
    client = scripted(
        [],
        use("screenshot"),
        use("record_controls", controls=[*tabs, button("Next", 10, 100, 80, 120)]),
        use("left_click", coordinate=[140, 20]),
        use("screenshot"),
        use("record_controls", controls=[*tabs, button("Submit", 10, 100, 80, 120)]),
        say("Two tabs."),
    )
    model = explore(app)
    explore_with_claude(driver, model, lambda what: True, client=client)
    contract = build_contract(model)
    tools = {c.title: c.id for c in contract.capabilities if c.backend == "vision"}
    e = Engine(contract, Policy(mode="read_write", approved=[*tools.values()]), connect=lambda *_: driver, settle=0.1)
    call = lambda label: e.call(next(v for k, v in tools.items() if label in k), {"dry_run": False})  # noqa: E731
    view["tab"] = 0
    assert [call("Submit")["success"] for _ in range(2)] == [True, True]
    before = list(app.pressed)
    assert call("Next")["error"] == "ELEMENT_NOT_FOUND" and app.pressed == before  # Submit is there now
    assert call("Clients")["success"] and call("Next")["success"]
