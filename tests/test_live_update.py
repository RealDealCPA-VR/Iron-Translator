"""The vendor ships a new version. Everything here goes through the command line, as an operator would."""

import json

import pytest
from live import install, iron, only_windows, running

pytestmark = [pytest.mark.live, only_windows]


def test_an_update_from_start_to_finish(tmp_path, person):
    exe, work, data = install(tmp_path, "v1"), tmp_path / "ws", str(tmp_path / "data")
    launch = ["--launch", "--arg=--data", f"--arg={data}"]
    done = iron("translate", exe, "--out", work, *launch)
    assert done.exit_code == 0, done.output
    assert iron("policy", work, "--mode", "read_write", "--approve", "reports_transmit_to_bank").exit_code == 0

    install(tmp_path, "v2")
    save = json.dumps(
        {"client_id": "NEW", "name": "New Co", "amount": "5", "dry_run": False, "expected_window": "Legacy Ledger"}
    )
    with running(exe, "--data", data):
        refused = json.loads(iron("call", work, "entry_save", save).stdout)
        assert refused["error"] == "VERSION_CHANGED" and "2.0.0.0" in refused["message"]

        drift = iron("drift", work)
        assert drift.exit_code == 4, drift.output  # breaking: the Memo field is gone
        report = json.loads((work / "reports" / "drift.json").read_text(encoding="utf-8"))
        moved = {m["old"]: m["status"] for m in report["matches"] if m["status"] != "same"}
        assert moved["entry/edit:txt_name"] == moved["entry/button:btn_save"] == "healed"
        assert moved["entry/edit:txt_memo"] == "missing"
        assert json.loads((work / "contract.json").read_text(encoding="utf-8"))["revision"] == 1  # nothing applied yet

        accepted = iron("accept", work)
        assert accepted.exit_code == 0 and "must be confirmed again" in accepted.output, accepted.output
        assert json.loads(iron("call", work, "entry_save", save).stdout)["error"] == "READ_ONLY"
        assert iron("policy", work, "--confirm").exit_code == 0
        verified = iron("verify", work)
        assert verified.exit_code == 0, verified.output
        result = json.loads(iron("call", work, "entry_save", save).stdout)  # the same call as before the update
        assert result["success"] and result["status_bar"] == "Saved NEW", result
        assert json.loads(iron("call", work, "adapter_status").stdout)["error"] == "UNKNOWN_CAPABILITY"
        again = iron("drift", work)
        assert again.exit_code == 0 and "Nothing to accept" in again.output, again.output
    assert (work / "history" / "contract.r1.json").exists() and (work / "history" / "contract.r2.json").exists()
