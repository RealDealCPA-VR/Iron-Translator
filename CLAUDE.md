# Iron Translator

Explores a Windows desktop program and builds a tested MCP server for it. Read `docs/ARCHITECTURE.md` first; its
Decisions section says why things are the way they are.

## Rules

- The runtime never guesses. Loose matching belongs in `drift/`, behind `iron accept`.
- Fail closed: unknown risk needs approval, writes default to a dry run, the default policy is read-only.
- Exploration must not press anything that could change data. Extend `safety.py` and its tests, not the crawler.
- Never record field values or rows in a map, a report or the audit log. Never touch password fields.
- A write is not done until it is known to be: read back after the focus moves, and report `OUTCOME_UNKNOWN` otherwise.
- Permission comes from `runtime/grants.py`, never from policy.json alone. Do not add another way around it, for tests either.
- A write must name the window it is for, and be refused if another one is open.
- When the real driver surprises you, teach `drivers/fake.py` the same behaviour and add an in-memory test.

## Commands

- `pytest -m "not live"`: in memory, no desktop needed
- `pytest -m live`: opens real windows; the test files are independent and can run at the same time
- `ruff check . && ruff format .`
- `iron schema`: run after changing `models.py`; a test compares the result with `schemas/`
