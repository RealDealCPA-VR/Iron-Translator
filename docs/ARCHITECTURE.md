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
| `models.py` | The files' data model |
| `safety.py` | Risk from wording, and what exploration may touch |
| `identify.py` | Flatten a window into controls; find a mapped control again, exactly |
| `drivers/base.py` | What a driver must do. `uia.py` is Windows; `fake.py` is an in-memory application for tests |
| `discover/` | PE and .NET metadata, COM registry and type libraries, ODBC, URL schemes, scripting hosts |
| `explore/crawler.py` | Deterministic exploration. `vision.py` adds Claude for self-drawn areas |
| `mapping/build.py` | Screens to tools. `enrich.py` improves the wording with Claude |
| `runtime/engine.py` | One call: arguments, policy, version, window, action, result |
| `runtime/grants.py` | What a person has allowed, and the question that Windows asks |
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

**Risk comes from wording and fails closed.** A label is split at "and", commas and slashes, and its worst part counts.
A harmless word counts only at the start: "Report" is safe in "Report Options", not in "Release Report". Anything else is
`unknown`, which needs approval. OK in a dialog is as risky as the command that opened the dialog.

**Buttons and menus are pressed with posted messages, not UI Automation's Invoke.** Invoke does not return while a modal
dialog is open, and it blocks every later UI Automation call until it times out.

**A write moves the focus; a read does not.** Many programs take in a field only when the focus leaves it, so a save
without that can send the old value. The focus goes to the button first, every field is read again, and only then is the
button pressed. A read must not take the focus, or what a person is typing elsewhere lands in the program.

**What cannot be known is said.** A press whose result cannot be read, or a program that closes during a save, is
`OUTCOME_UNKNOWN`: not a success, and not a failure that is safe to repeat.

**A window is read level by level and stops at lists.** Reading a whole tree at once timed out on a list of 3,000 rows.
Rows are fetched by page, and only when asked for.

**Menus are read from the window's menu handle** where there is one, so they never have to open on screen.

**Facts are read while a control is showing.** A list on a hidden tab reports no columns. Reading it later made the map
depend on which tab was open.

**An approval belongs to controls, not to a tool's name.** If any control the tool uses, or passes on its way, was
re-matched in an update, the approval ends.

**A write names its window.** The most costly mistake is a correct save to the wrong client. Every result carries the title
of what is open, and a write must repeat it. The check happens once, before anything is typed. If someone switches clients
after that, the fields no longer hold what was typed, and the second look at them stops the save.

**policy.json asks; a person gives.** An agent with access to files could edit it. What counts is the part of it that was
confirmed, kept under `HKEY_LOCAL_MACHINE`, where an ordinary program can read but not write. The question is shown by an
elevated window, because Windows keeps ordinary programs from sending input to one. It runs PowerShell with an inline
script, so none of our own files, which the user can change, runs elevated. The grant holds a hash of the contract:
otherwise an agent could turn "delete" into "read" there. Reading needs no grant, so the way to a screen may only select tabs
and open what the program itself labels "...". Being stricter needs nobody, but lasts only once it is confirmed, so
`iron policy` asks even for a block alone: reading needs no grant, so a block on a reading tool is all that keeps an agent
from that data. Every part of the runtime reads both places, and a missing policy.json stops everything rather than
counting as "nothing asked". A server that runs as administrator could write there too, so do not run one that way.

**Controls are let go at once.** Letting go of a control can take a minute while its program does not answer. A function
that calls itself from inside another is a reference cycle, and what it holds then waits for Python's garbage collector,
which can run during a freeze. So the code that walks a tree of controls is a plain function.

**Titles stay out of the map.** A window's title often names the open client, so screens take the name of the program or
of the command that opened them. Recently opened files are left out of menus, and reports hold error codes, not messages.

**A picture must match at full size.** Self-drawn buttons are known only by sight, and "Post 1" and "Post 2" differ in a
dozen pixels. A tab gets a second picture, open and closed, but only when Claude names the same tab again. The picture
after a click is never kept by itself: "Submit" may now be where "Next" was.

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
| locate | Every mapped control is found, exactly once, by the same rules a call uses |
| read | Every read tool works and matches its schema |
| dry_run | The plan is made and no field changes |
| round_trip | Only with `--allow-writes`: each field is written, read back and restored. Save is never pressed |

A tool that fails is switched off in the contract. It comes back when it passes the check that it failed. A
missing control switches off the tools that use it, not the whole screen.

## Extending

- **Another platform:** implement `drivers/base.py`. Everything above it works with nodes, not windows.
- **Another route,** such as ODBC: add a finding in `discover/`, a `backend` in `models.py`, a mapper in
  `mapping/build.py`, and a branch in `Engine.call`. Keep the gate in front of it.
- **More risk words, or another language:** `_ANYWHERE` and `_FIRST` in `safety.py`. Add a case to `tests/test_safety.py`.
