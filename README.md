<div align="center">

<img src="docs/assets/banner.svg" alt="Iron Translator: a legacy program goes in, an MCP server comes out" width="100%">

### That program from 2004 with no API? Your AI agent can use it now.

[![Tests](https://github.com/RealDealCPA-VR/Iron-Translator/actions/workflows/tests.yml/badge.svg)](https://github.com/RealDealCPA-VR/Iron-Translator/actions/workflows/tests.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
![Python](https://img.shields.io/badge/python-3.12%2B-3776AB)
![Windows](https://img.shields.io/badge/platform-Windows-0078D4)
![MCP](https://img.shields.io/badge/speaks-MCP-ff7a1a)

</div>

A lot of real work still happens in desktop programs that will never get an API. The ledger. The tax package. The
inventory system whose vendor stopped answering in 2011.

**Iron Translator reads the program's own screens and builds an [MCP](https://modelcontextprotocol.io) server for it.**
No source code. No vendor. No screen-recorded macros that break when a window moves.

```powershell
iron translate "C:\Program Files\Ledger\Ledger.exe"
```

It finds any SDK the program already has, walks its screens, writes a machine-readable contract, builds the adapter, and
**tests every tool against the running program** before you use one. When the vendor ships an update, it tells you exactly
what moved.

## See it work

This is the bundled demo, a small bookkeeping program with no API. The whole run takes about 8 seconds:

```
2/4 Exploring
  main    Legacy Ledger: 8 control(s)
  tab     Clients: 2 control(s)
  tab     Entry: 7 control(s)
  dialog  Preferences: 4 control(s)
  dialog  Trial Balance: 2 control(s)
  dialog  About: 1 control(s)
  Left alone: Exit, Transmit to Bank, Delete Client
3/4 Building
11 tool(s).
4/4 Verifying
Verification: 21 passed, 0 failed, 0 skipped.
```

Note the "Left alone" line. It saw the dangerous buttons and did not touch them.

Now an agent wants to add a client. Its first call changes nothing, and shows the plan:

```jsonc
// entry_save {"client_id": "NEWCO", "name": "New Company LLC", "amount": "1250", "state": "TX"}
{
  "window": "Legacy Ledger",
  "dry_run": true,
  "plan": [
    {"set": "client_id", "from": "",   "to": "NEWCO"},
    {"set": "name",      "from": "",   "to": "New Company LLC"},
    {"set": "amount",    "from": "",   "to": "1250"},
    {"set": "state",     "from": "CA", "to": "TX"},
    {"press": "Save"}
  ],
  "note": "Nothing was changed. If `window` is the right client or file, call again with dry_run false and
           expected_window set to it."
}
```

The real call must name that window. If someone has opened another client since, nothing is typed. With writes allowed,
`dry_run: false` and the right window, it types each value, reads each one back, and only then presses Save:

![The demo program after the call: the entry form is filled in and says Saved NEWCO, and the new client is in the list](docs/assets/demo.png)

And if the agent gets ideas about the bank:

```jsonc
// reports_transmit_to_bank {"dry_run": false}
{
  "success": false,
  "error": "NOT_APPROVED",
  "message": "'reports_transmit_to_bank' (risk: external) is not approved.",
  "remediation": "Only a person can approve this tool, with `iron policy <workspace> --approve <tool>`. A file edit does not."
}
```

## Built from first principles

What must be true before you let an agent near software that holds real money?

1. **The screen is an API.** Every legacy program already publishes one: labels, fields, buttons, lists. Windows exposes
   it to screen readers. Iron Translator reads the same structure, so it works with controls, not pixels.
2. **A wrong click costs more than no click.** So it never guesses. If a control is missing, or two match, the call stops
   and says why. Fuzzy matching happens only in a report that a person approves.
3. **A tool is not real until it has been tested.** Each one is checked against the live program. One that fails is
   switched off until it passes.
4. **Permission is given, not assumed.** Adapters start read-only. Anything that deletes, sends, pays, prints or exits,
   or that it cannot classify, needs your approval by name. Only a person can give it: Windows asks, and an agent that
   edits the policy file gets nothing.
5. **Software changes.** Every contract knows which build it was made for. A different build refuses writes until you have
   seen what changed.

## How it fits together

```mermaid
flowchart LR
    EXE[Legacy program] --> D[discover<br/>SDKs and APIs]
    EXE --> X[explore<br/>screens and workflows]
    D --> C[(contract<br/>schemas, steps, risk)]
    X --> C
    C --> A[MCP adapter]
    A --> AG[Your agent]
    C <--> V[verify<br/>every tool]
    EXE -. vendor update .-> R[drift<br/>what moved]
    R -- you accept --> C
```

| Command | What you get |
|---|---|
| `iron discover` | COM classes, type libraries, .NET and native exports, ODBC drivers, URL schemes, scripting hosts, and which route to prefer |
| `iron explore` | A map of screens, tabs, menus, dialogs and fields, and the steps that reach each one |
| `iron build` | The contract, with JSON Schemas for every tool, and a ready-to-run MCP adapter |
| `iron verify` | A report on every tool, and a pytest suite you can run yourself |
| `iron drift` | What an update moved, renamed, added or removed |
| `iron accept` | A new contract revision with the same tool names. The old one is kept |

`iron translate` runs the first four in order.

## Quick start

You need Windows, Python 3.12 or later, and [uv](https://docs.astral.sh/uv/).

```powershell
git clone https://github.com/RealDealCPA-VR/Iron-Translator
cd Iron-Translator
uv venv
uv pip install -e ".[dev,ai]"
.venv\Scripts\activate
```

Build the demo and translate it:

```powershell
python examples\legacy_ledger\build.py
iron translate examples\legacy_ledger\bin\v1\LegacyLedger.exe --launch
```

**For your own program,** open it, sign in, leave it on its main window, and run `iron translate` on its `.exe` without
`--launch`. Use a test company or a copy of the data the first time.

Then paste the entry from `workspaces\<program>\adapter\mcp.json` into Claude Code, Claude Desktop or any other MCP
client. When you are ready for more than reading:

```powershell
iron policy workspaces\legacy_ledger --mode read_write
iron policy workspaces\legacy_ledger --approve clients_delete_client
```

Windows asks for an administrator's consent, then shows exactly what will be allowed. Your answer is stored where ordinary
programs cannot write, and holds only for these tools as they are now. After an update you are asked again
(`iron policy <workspace> --confirm`).

## When the vendor ships an update

Version 2 of the demo renames a menu, a field and the Save button, and removes a field. Compare it with your adapter:

```powershell
iron drift workspaces\legacy_ledger --exe examples\legacy_ledger\bin\v2\LegacyLedger.exe --launch
```

```
Verdict: breaking

  Reports > Trial Balance   ->  Reporting > Trial Balance    healed   0.91
  Name                      ->  Client Name                  healed   0.82
  Save                      ->  Save Client                  healed   0.76
  Memo                      ->  -                            missing

  entry_save: inputs_removed - memo (breaking)
  entry_save: inputs_added - email
```

<sub>Shortened from the report.</sub>

Nothing changes until you run `iron accept`. Tool names stay the same, so your agent's prompts keep working. A doubtful
match is never decided for you: settle it with `--confirm OLD=NEW`, or `--confirm OLD=` if the control is gone. If a
re-matched control belonged to a tool you had approved, that approval is withdrawn and you are asked again. The exit code
is 0 (compatible), 3 (needs review) or 4 (breaking), so a scheduled job can watch for updates.

## Your data stays yours

- **Exploring is gentle.** It switches tabs, lists menus, and opens only dialogs whose label ends in "...". It closes
  them without pressing OK.
- **Structure is kept, data is not.** Maps hold labels, column names and drop-down choices, never field values, rows,
  window titles or recently opened files.
- **No credentials, ever.** Password fields are never read or written. A person signs in.
- **The audit log** records which fields were used, not what was in them.
- **Building needs no AI model.** Exploring, building and verifying all happen on your computer.

**Using an adapter is different. Whatever a tool reads goes to the agent that called it, and so, for most agents, to the
company that runs its AI model.** That includes the window's title, which often names the client. For regulated data, such
as tax returns, payroll or health records, find out first what the law, your clients and your agreement with that company
allow. In the United States, tax preparers should look at section 7216 of the tax code.

Drop-down choices and tab names can themselves be data, such as a list of clients. Look at `model.json` before you share a
workspace. Git ignores `workspaces/` for this reason.

## Optional: let Claude help

Two options use Claude (`claude-opus-5-6`), and both are off by default:

- **`iron explore --vision`** shows Claude the program's window to find buttons the program draws itself. It asks first,
  because whatever is on screen is in the picture. Add `--clicks` to let Claude click, with your yes each time. It can
  never type.
- **`iron build --enrich`** sends labels and tool names, never values, and gets back clearer descriptions. It can raise a
  tool's risk but never lower it.

```powershell
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

Opus 5.6 requires 30-day data retention. If Claude declines a request, the API retries it on a fallback model.

## Honest limits

- **Early days.** It has been tested on small WinForms and WPF programs, including the demo, and on Windows' own
  Character Map. It has not been tested on a commercial accounting or tax package. The Claude features have been tested
  against a simulated API only.
- **Windows only**, in a signed-in desktop session. A program that runs as administrator can only be driven by an
  Iron Translator that does too.
- **Self-drawn grids can't be read.** Vision can find the buttons in them, but a field that can't be read back gets no
  tool.
- **Date pickers get no tool.** Windows gives automation no way to type into them.
- **Writing brings the program to the front,** because many programs save a field only when the focus leaves it. Do not
  type during a write. Reading works in the background.
- **The window's title must say what is open.** The client check compares titles. If a program shows the same title for
  every client, the check cannot help, and exploring says so.
- **An agent with a shell needs no adapter.** The permissions here stop an agent from widening its own access. They cannot
  stop a program that runs under your Windows account from operating other programs by itself. Give an agent the adapter,
  not a command line, on a computer with real data.
- **One copy, one main window.** With two clients open side by side, calls stop rather than choose.
- **ODBC drivers and data files are reported, not used.** No tools are generated for them yet.
- **In-process COM classes must match Python's bitness.** Use 32-bit Python for a 32-bit SDK.
- **The risk rules know English.** Labels in other languages count as unknown and need approval.
- **Captions that change are new captions.** A button that says "Delete (3)" today and "Delete (4)" tomorrow is refused,
  because the wording is how the tool knows what it presses.
- **One tool covers one screen.** Longer processes are left to the agent.

## Development

```powershell
pytest -m "not live"
pytest -m live
ruff check .
```

The live tests open real windows for about a minute. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) explains how it works,
why it was built this way, and how to add a platform, a backend or a language.

Iron Translator generalizes what [LacertMCP](https://github.com/RealDealCPA-VR/LacertMCP) did by hand for one program.

[Apache 2.0](LICENSE)
