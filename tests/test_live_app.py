"""The example WinForms application, driven for real, including through an MCP client."""

import ctypes
import json
import sys
from pathlib import Path

import pytest
from conftest import Agent
from live import install, only_windows, running

from irontranslator.adapter.generate import generate
from irontranslator.drivers.base import poll
from irontranslator.explore.crawler import Explorer
from irontranslator.mapping.build import build_contract
from irontranslator.models import Contract, Policy, load, save
from irontranslator.runtime import grants
from irontranslator.verify.suite import verify

pytestmark = [pytest.mark.live, only_windows]


@pytest.fixture(scope="module")
def ledger(tmp_path_factory):
    folder = tmp_path_factory.mktemp("live")
    exe = install(folder, "v1")
    with running(exe, "--data", str(folder / "data")) as driver:
        from irontranslator.discover import identify

        contract = build_contract(Explorer(driver, identify(exe)).run())
        yield driver, contract, folder


def engine(driver, contract, **policy):
    return Agent(contract, Policy(**policy), connect=lambda *_: driver)


def test_exploring_left_no_trace(ledger):
    driver, contract, folder = ledger
    assert not list((folder / "data").iterdir())
    assert len(driver.windows()) == 1
    assert {x["label"] for x in contract.model.skipped} == {"Exit", "Transmit to Bank", "Delete Client"}


def test_a_relative_path_finds_the_program_and_is_stored_in_full(ledger, monkeypatch):
    from irontranslator.discover import identify
    from irontranslator.drivers.uia import UiaDriver

    driver, _, folder = ledger
    monkeypatch.chdir(folder)
    relative = Path("app") / "LegacyLedger.exe"
    assert UiaDriver.attach(relative).pid == driver.pid
    assert identify(relative).exe == str((folder / relative).resolve())


def test_verification_passes_including_round_trips(ledger):
    driver, contract, folder = ledger
    report = verify(contract, lambda *_: driver, allow_writes=True)
    assert report.ok, report.markdown()
    assert any(c.kind == "round_trip" for c in report.checks)
    assert not (folder / "data" / "ledger.tsv").exists()  # typed, read back and restored, never saved


def test_save_then_read_back_from_the_list_and_a_report(ledger):
    driver, contract, folder = ledger
    e = engine(driver, contract, mode="read_write")
    result = e.call(
        "entry_save",
        {
            "client_id": "ZED",
            "name": "Zed (Co) 50%",
            "amount": "12.5",
            "state": "TX",
            "active": False,
            "dry_run": False,
        },
    )
    assert result["success"] and result["status_bar"] == "Saved ZED", result
    row = next(r for r in e.call("list_clients")["rows"] if r["Client ID"] == "ZED")
    assert row == {"Client ID": "ZED", "Name": "Zed (Co) 50%", "Amount": "12.5", "State": "TX", "Active": "No"}
    assert "ZED\tZed (Co) 50%\t12.5\tTX\tNo" in (folder / "data" / "ledger.tsv").read_text()
    trial = e.call("list_trial_balance")
    assert trial["rows"][-1] == {"Account": "TOTAL", "Balance": "1353.0"}
    assert len(driver.windows()) == 1


def test_the_applications_own_refusal_is_reported(ledger):
    driver, contract, _ = ledger
    result = engine(driver, contract, mode="read_write").call(
        "entry_save", {"client_id": "MUCHTOOLONG", "dry_run": False}
    )
    assert result["messages"] == [{"title": "Validation", "text": "Client ID must be 1 to 8 characters."}]
    assert len(driver.windows()) == 1


def test_a_transmission_needs_approval(ledger):
    driver, contract, folder = ledger
    sent = folder / "data" / "ledger.tsv.transmitted"
    assert (
        engine(driver, contract, mode="read_write").call("reports_transmit_to_bank", {"dry_run": False})["error"]
        == "NOT_APPROVED"
    )
    assert not sent.exists()
    ok = engine(driver, contract, mode="read_write", approved=["reports_transmit_to_bank"])
    assert ok.call("reports_transmit_to_bank", {"dry_run": False})["success"] and sent.exists()


SERVER = """
from pathlib import Path
from irontranslator.runtime import grants, server
allowed = Path({allowed!r})
grants.read = lambda folder: grants.Grant.model_validate_json(allowed.read_text()) if allowed.exists() else None
server.serve(Path({adapter!r}))
"""


async def test_an_mcp_client_over_stdio(ledger):
    from mcp.client.client import Client
    from mcp.client.stdio import StdioServerParameters

    _, contract, folder = ledger
    adapter = generate(contract, folder / "adapter")
    allowed = folder / "allowed.json"  # stands in for what a person confirmed
    server = folder / "server.py"
    server.write_text(SERVER.format(allowed=str(allowed), adapter=str(adapter)))
    async with Client(StdioServerParameters(command=sys.executable, args=[str(server)])) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert "entry_save" in tools and "reports_transmit_to_bank" not in tools
        assert tools["list_clients"].annotations.read_only_hint
        status = (await client.call_tool("adapter_status", {})).structured_content
        assert status["ready"] and status["mode"] == "read_only" and not status["version_warning"]
        rows = await client.call_tool("list_clients", {"limit": 2})
        assert not rows.is_error and rows.structured_content["rows"][0]["Client ID"] == "ACME"
        write = {"client_id": "MCP1", "name": "Via MCP", "amount": "1", "dry_run": False}
        write["expected_window"] = rows.structured_content["window"]
        refused = await client.call_tool("entry_save", write)
        assert refused.is_error and refused.structured_content["error"] == "READ_ONLY"
        save(Policy(mode="read_write"), adapter / "policy.json")
        refused = await client.call_tool("entry_save", write)
        assert refused.structured_content["error"] == "READ_ONLY"  # a file is not a person
        save(grants.Grant(contract=grants.digest(contract), policy=Policy(mode="read_write")), allowed)
        saved = await client.call_tool("entry_save", write)
        assert not saved.is_error and saved.structured_content["status_bar"] == "Saved MCP1"
        (adapter / "policy.json").write_text("{damaged")
        assert [t.name for t in (await client.list_tools()).tools] == ["adapter_status"]
    log = [json.loads(line) for line in (adapter / "logs" / "audit.jsonl").read_text().splitlines()]
    assert [x["error"] for x in log] == ["", "READ_ONLY", "READ_ONLY", ""] and "Via MCP" not in json.dumps(log)
    assert load(Contract, adapter / "contract.json") == contract


def test_a_sign_in_window_is_left_for_a_person(ledger, tmp_path):
    _, contract, folder = ledger
    with running(folder / "app" / "LegacyLedger.exe", "--data", str(tmp_path), "--sign-in") as driver:
        assert poll(lambda: len(driver.windows()) == 2, 2)
        assert engine(driver, contract).call("read_entry")["error"] == "SIGN_IN_REQUIRED"
        assert len(driver.windows()) == 2


def test_a_minimized_window_is_restored_without_taking_the_focus(ledger, tmp_path):
    driver, contract, folder = ledger
    user32 = ctypes.windll.user32
    window = ctypes.c_void_p(driver.windows()[0].handle)
    with running(folder / "app" / "LegacyLedger.exe", "--data", str(tmp_path)) as other:
        user32.ShowWindow(window, 6)
        assert poll(lambda: user32.IsIconic(window), 2)
        other.focus(other.windows()[0])
        assert engine(driver, contract).call("list_clients")["success"] and not user32.IsIconic(window)
        assert user32.GetForegroundWindow() != window.value


def test_a_frozen_program_is_not_mistaken_for_a_closed_one(ledger):
    driver, contract, _ = ledger
    driver._proc.suspend()
    try:
        assert engine(driver, contract).call("read_entry")["error"] == "NOT_RESPONDING"
    finally:
        driver._proc.resume()
    assert poll(lambda: engine(driver, contract).call("read_entry")["success"], 5)


def test_two_copies_are_refused(ledger, tmp_path):
    _, contract, folder = ledger
    with running(folder / "app" / "LegacyLedger.exe", "--data", str(tmp_path)):
        assert Agent(contract).call("read_entry")["error"] == "SEVERAL_COPIES"
