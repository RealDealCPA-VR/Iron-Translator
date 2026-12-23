# Architecture

```
 program.exe
     |
     +-- discover --> discovery.json --+
     |                                 |
     +-- explore ---> model.json ------+--> build --> contract.json --> adapter/ --> MCP client
     |                                                   |    ^
     +-- verify <-- every tool, against the program -----+    |
     |                                                        |
     +-- drift ---> proposed.json --> (a person reviews) --> accept
```

The **contract** is the centre. It holds the mapped screens, the tools with their input and output schemas, the steps
each one takes, and its risk. The adapter is a generic runtime plus that file: no code is generated per application, so
a fix to the runtime reaches every adapter. `schemas/` has the JSON Schemas of the files.

## Modules

| Path (`src/irontranslator/`) | Job |
|---|---|
| `models.py` | The files' data model, and the contract fingerprint |
| `safety.py` | Risk from wording, and what exploration may touch |
| `identify.py` | Flatten a window into controls; find a mapped control again, exactly |
| `drivers/base.py` | What a driver must do. `uia.py` is Windows; `fake.py` is an in-memory application for tests |
| `discover/` | PE and .NET metadata, COM registry and type libraries, ODBC, URL schemes, scripting hosts |
| `explore/crawler.py` | Deterministic exploration. `vision.py` adds Claude for self-drawn areas |
| `mapping/build.py` | Screens to tools. `enrich.py` improves the wording with Claude |
| `runtime/engine.py` | One call: arguments, policy, version, window state, action, result |
| `runtime/navigate.py` | Reach a screen and get back. Exploration and the runtime share it |
| `runtime/server.py` | MCP over stdio |
| `adapter/generate.py` | Writes the adapter folder |
| `verify/suite.py` | The checks, and switching off tools that fail them |
| `drift/compare.py` | Fuzzy matching, the report, and the proposed contract |

## Tools it makes

| Kind | From | Example |
|---|---|---|
| `read` | a screen with fields | `read_entry` |
| `table` | a list or grid | `list_clients` |
| `fill` | the same fields, without saving | `fill_entry` |
| `submit` | fields plus a button | `entry_save` |
| `command` | a lone button or menu item | `file_refresh_list` |
| `com` | a method in the program's type library | `com_<class>_<method>`; always needs approval |

## Decisions

**The runtime matches exactly; only `drift` matches loosely.** A near miss in a tax return is worse than an error. Loose
matching happens where its result is a report that a person accepts.

**Risk comes from wording and fails closed.** The most dangerous reading of a label wins, and an unrecognised one is
`unknown`, which needs approval.

**Buttons and menus are pressed with posted messages, not UI Automation's Invoke.** Invoke does not return while a modal
dialog is open, and it blocks every later UI Automation call until it times out.

**Menus are read from the window's menu handle** where there is one, so they never have to open on screen.

**Facts are read while a control is showing.** A list on a hidden tab reports no columns. Reading it later made the map
depend on which tab was open.

**The policy file is read on every call.** Caching by timestamp missed a change saved within the same clock tick, so a
revoked approval could linger.

**One worker thread owns the application.** The program has one cursor and one focus; overlapping calls would mix.

**Registry facts outrank documentation.** Discovery reports what is registered on this computer, since vendor documents
are often about another version.

**Exploration does not use a model unless asked.** The same program gives the same map, which is what makes `drift`
meaningful.

## Verification

| Check | Proves |
|---|---|
| contract | Schemas are valid; every step points at a mapped control; no password fields |
| gate | With the default policy, each tool that changes anything is refused before it reaches the program |
| locate | Every mapped control is found, exactly once |
| read | Every read tool works and matches its schema |
| dry_run | The plan is made and no field changes |
| round_trip | Only with `--allow-writes`: each field is written, read back and restored. Save is never pressed |

A tool that fails is switched off in the contract. It comes back when it passes.

## Extending

- **Another platform:** implement `drivers/base.py`. Everything above it works with nodes, not windows.
- **Another route,** such as ODBC: add a finding in `discover/`, a `backend` in `models.py`, a mapper in
  `mapping/build.py`, and a branch in `Engine.call`. Keep the gate in front of it.
- **More risk words, or another language:** `_WORDS` in `safety.py`. Add a case to `tests/test_safety.py`.
