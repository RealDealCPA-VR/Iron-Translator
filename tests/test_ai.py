"""The Claude features, against a stand-in for the API. No request leaves the machine."""

import json

import httpx2
import pytest

anthropic = pytest.importorskip("anthropic")

from irontranslator.drivers.fake import FakeDriver  # noqa: E402
from irontranslator.explore.vision import SeenControl, add_controls, explore_with_claude  # noqa: E402
from irontranslator.mapping.build import build_contract  # noqa: E402
from irontranslator.mapping.enrich import Reply, ToolText, apply  # noqa: E402
from irontranslator.models import Policy, Risk  # noqa: E402
from irontranslator.pixels import dhash, distance  # noqa: E402
from irontranslator.runtime.engine import Engine  # noqa: E402


def picture(shift=0):
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (640, 420), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((100 + shift, 100, 180 + shift, 130), fill="navy")
    draw.line((110 + shift, 105, 170 + shift, 125), fill="white", width=4)
    return image


def test_vision_loop(app):
    from conftest import explore

    sent = []

    def reply(request):
        sent.append(json.loads(request.content))
        turns = [
            (
                [{"type": "tool_use", "id": "t1", "name": "screenshot", "toolset_name": "computer", "input": {}}],
                "tool_use",
            ),
            (
                [
                    {
                        "type": "tool_use",
                        "id": "t2",
                        "name": "record_controls",
                        "input": {
                            "controls": [
                                {"label": "Post Batch", "kind": "button", "box": [100, 100, 180, 130]},
                                {"label": "Ledger grid", "kind": "data", "box": [0, 200, 600, 400]},
                                {"label": "Off screen", "kind": "button", "box": [9000, 1, 9100, 20]},
                            ]
                        },
                    }
                ],
                "tool_use",
            ),
            ([{"type": "text", "text": "A ledger."}], "end_turn"),
        ]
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

    client = anthropic.Anthropic(api_key="test", http_client=httpx2.Client(transport=httpx2.MockTransport(reply)))
    model = explore(app)
    driver = FakeDriver(app)
    driver.capture = lambda w: picture()
    assert explore_with_claude(driver, model, client=client) == "A ledger."

    toolset = next(t for t in sent[0]["tools"] if t.get("type") == "computer_toolset_20260801")
    assert all(not toolset["configs"][m]["enabled"] for m in ("left_click", "type", "key"))
    assert sent[1]["messages"][-1]["content"][0]["content"][-1]["type"] == "image"
    element = model.elements()["main/vision:post_batch"]
    assert element.visual_hash and "main/vision:off_screen" not in model.elements()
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


def test_hash_tolerates_noise_not_change():
    a = picture().crop((90, 90, 190, 140))
    assert (
        distance(dhash(a), dhash(a.resize((99, 50))))
        <= 8
        < distance(dhash(a), dhash(picture(40).crop((90, 90, 190, 140))))
    )


def test_sight_only_fields_are_not_automated(app):
    from conftest import explore

    model = explore(app)
    assert (
        add_controls(model, "main", picture(), 1.0, [SeenControl(label="Amt", kind="field", box=[1, 1, 50, 20])]) == []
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
