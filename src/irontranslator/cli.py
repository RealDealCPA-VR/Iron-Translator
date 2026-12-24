"""iron: explore a legacy application, map it, and serve it over MCP."""

from __future__ import annotations

import json
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer

from .errors import IronError
from .identify import slug
from .models import AppModel, Contract, Discovery, Policy, load, save

app = typer.Typer(no_args_is_help=True, add_completion=False, help=__doc__, pretty_exceptions_enable=False)

Exe = Annotated[Path, typer.Argument(help="The application's .exe file.", exists=True, dir_okay=False)]
Work = Annotated[Path, typer.Argument(help="The application's workspace folder.", exists=True, file_okay=False)]
Out = Annotated[Path | None, typer.Option("--out", help="Workspace folder. Default: workspaces/<application>.")]
Launch = Annotated[bool, typer.Option("--launch", help="Start the application, and close it afterwards.")]
Args = Annotated[list[str] | None, typer.Option("--arg", help="Argument for --launch. Repeat for more than one.")]
Sdk = Annotated[list[Path] | None, typer.Option("--sdk-dir", help="Folder of a separately installed SDK.")]
Hint = Annotated[list[str] | None, typer.Option("--hint", help="Vendor or product word to look for in the registry.")]


def _say(text: str = "") -> None:
    typer.echo(text)


@contextmanager
def _session(exe: Path, launch: bool, args: list[str] | None):
    """The running application; one that we started is asked to close at the end."""
    from .drivers.uia import UiaDriver

    driver = UiaDriver.launch(exe, args) if launch else UiaDriver.attach(exe)
    try:
        yield driver
    finally:
        if launch and driver.alive():
            for window in reversed(driver.windows()):
                driver.close_window(window)


def _workspace(exe: Path, out: Path | None) -> Path:
    from .discover import identify

    return out or Path("workspaces") / (slug(identify(exe).name) or slug(exe.stem))


def _explore(driver, exe: Path, observe: bool) -> AppModel:
    from .discover import identify
    from .explore.crawler import Explorer

    return Explorer(driver, identify(exe), "observe" if observe else "navigate").run()


def _summary(model: AppModel) -> None:
    for s in model.screens:
        _say(f"  {s.kind:7} {s.title}: {len(s.elements)} control(s)")
    if model.skipped:
        _say(f"  Left alone: {', '.join(x['label'] for x in model.skipped)}")
    for note in model.notes:
        _say(f"  Note: {note}")


@app.command()
def doctor() -> None:
    """Check that this computer can run Iron Translator."""
    import ctypes
    import importlib.util

    ok = True

    def row(good: bool, name: str, detail: str, needed: bool = True) -> None:
        nonlocal ok
        ok = ok and (good or not needed)
        _say(f"  {'ok  ' if good else 'FAIL' if needed else 'none'}  {name}: {detail}")

    windows = sys.platform == "win32"
    row(windows, "Windows", "UI Automation and COM available" if windows else "live mode needs Windows")
    if windows:
        try:
            from .drivers import uia  # noqa: F401

            row(True, "UI Automation", "loaded")
        except Exception as e:
            row(False, "UI Automation", str(e))
        admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
        row(
            True,
            "Elevation",
            "administrator" if admin else "standard user (cannot drive programs run as administrator)",
        )
        row(True, "Python", f"{8 * ctypes.sizeof(ctypes.c_void_p)}-bit; in-process COM classes must match this")
    ai = importlib.util.find_spec("anthropic") is not None
    row(
        ai,
        "Claude features (--vision, enrich)",
        "installed" if ai else "optional: pip install irontranslator[ai]",
        False,
    )
    raise typer.Exit(0 if ok else 1)


@app.command()
def discover(exe: Exe, out: Out = None, sdk_dir: Sdk = None, hint: Hint = None) -> None:
    """Find SDKs, COM classes, type libraries, ODBC drivers and data files that belong to an application."""
    from .discover import discover as run

    work = _workspace(exe, out)
    result = run(exe, sdk_dir, hint)
    save(result, work / "discovery.json")
    toolkits = ", ".join(result.app.toolkits) or "unknown toolkit"
    _say(f"{result.app.name} {result.app.version} ({result.app.bitness}-bit, {toolkits})")
    for f in result.findings:
        _say(f"  {f.kind:13} {f.name}" + (f"  [{len(f.members)} members]" if f.members else ""))
    _say("Routes, best first:")
    for i, line in enumerate(result.recommendation, 1):
        _say(f"  {i}. {line}")
    _say(f"Saved {work / 'discovery.json'}")


@app.command()
def explore(
    exe: Exe,
    out: Out = None,
    launch: Launch = False,
    arg: Args = None,
    observe: Annotated[bool, typer.Option(help="Only look at the open window; switch and open nothing.")] = False,
    vision: Annotated[bool, typer.Option(help="Also show the main window to Claude, to map self-drawn areas.")] = False,
    clicks: Annotated[bool, typer.Option(help="With --vision: let Claude click, asking you each time.")] = False,
) -> None:
    """Map an application's screens, tabs, menus and dialogs. Presses nothing that could change data."""
    work = _workspace(exe, out)
    if vision:
        typer.confirm(
            "This sends pictures of the application window, with any data on screen, to the Claude API. Continue?",
            abort=True,
        )
    with _session(exe, launch, arg) as driver:
        model = _explore(driver, exe, observe)
        if vision:
            from .explore.vision import explore_with_claude

            _say(
                explore_with_claude(driver, model, (lambda what: typer.confirm(f"Allow: {what}?")) if clicks else None)
            )
    save(model, work / "model.json")
    _summary(model)
    _say(f"Saved {work / 'model.json'}")


@app.command()
def build(
    work: Work,
    enrich: Annotated[
        bool, typer.Option(help="Let Claude write clearer descriptions. Sends labels, not data.")
    ] = False,
) -> None:
    """Make the contract (schemas) and the MCP adapter from a workspace's map."""
    from .adapter.generate import generate
    from .mapping.build import build_contract

    if (work / "contract.json").exists():
        raise typer.BadParameter("This workspace already has a contract. Use `iron drift` so tool names stay the same.")
    found = work / "discovery.json"
    contract = build_contract(load(AppModel, work / "model.json"), load(Discovery, found) if found.exists() else None)
    if enrich:
        from .mapping.enrich import enrich as run

        for tool in run(contract):
            _say(f"  Risk raised: {tool}")
    _store(work, contract)
    generate(contract, work / "adapter")
    _say(f"{len(contract.capabilities)} tool(s). Adapter: {work / 'adapter'}")


def _store(work: Path, contract: Contract) -> None:
    save(contract, work / "contract.json")
    save(contract, work / "history" / f"contract.r{contract.revision}.json")


def _verify(work: Path, driver, allow_writes: bool) -> bool:
    from .adapter.generate import generate
    from .verify.suite import quarantine
    from .verify.suite import verify as run

    contract, policy_file = load(Contract, work / "contract.json"), work / "adapter" / "policy.json"
    blocked = load(Policy, policy_file).blocked if policy_file.exists() else []
    report = run(contract, lambda *_: driver, allow_writes, driver is not None, blocked=blocked)
    off = quarantine(contract, report)
    _store(work, contract)
    generate(contract, work / "adapter")
    save(report, work / "reports" / "verification.json")
    (work / "reports" / "verification.md").write_text(report.markdown(), encoding="utf-8")
    n = report.counts()
    _say(f"Verification: {n['pass']} passed, {n['fail']} failed, {n['skip']} skipped.")
    for c in report.checks:
        if c.status == "fail":
            _say(f"  FAIL {c.id}: {c.detail}")
    if off:
        _say(f"  Switched off until they pass: {', '.join(off)}")
    return report.ok


@app.command()
def verify(
    work: Work,
    launch: Launch = False,
    arg: Args = None,
    offline: Annotated[bool, typer.Option(help="Contract and permission checks only.")] = False,
    allow_writes: Annotated[
        bool, typer.Option(help="Also type into fields and restore them. Use a test copy.")
    ] = False,
) -> None:
    """Test every tool against the application and switch off those that fail."""
    if offline:
        raise typer.Exit(0 if _verify(work, None, False) else 1)
    with _session(Path(load(Contract, work / "contract.json").app.exe), launch, arg) as driver:
        ok = _verify(work, driver, allow_writes)
    raise typer.Exit(0 if ok else 1)


@app.command()
def translate(
    exe: Exe, out: Out = None, launch: Launch = False, arg: Args = None, sdk_dir: Sdk = None, hint: Hint = None
) -> None:
    """Do it all: discover, explore, build and verify."""
    from .discover import discover as run

    work = _workspace(exe, out)
    if (work / "contract.json").exists():
        raise typer.BadParameter(f"{work} already has a contract. Use `iron drift {work}` to update it.")
    _say("1/4 Looking for SDKs and APIs")
    discovery = run(exe, sdk_dir, hint)
    save(discovery, work / "discovery.json")
    for line in discovery.recommendation:
        _say(f"  {line}")
    with _session(exe, launch, arg) as driver:
        _say("2/4 Exploring")
        model = _explore(driver, exe, False)
        save(model, work / "model.json")
        _summary(model)
        _say("3/4 Building")
        build(work, False)
        _say("4/4 Verifying")
        ok = _verify(work, driver, False)
    _say("What a tool reads goes to the agent that called it, and so to the company that runs its AI model.")
    _say(f"Tools: {work / 'adapter' / 'TOOLS.md'}")
    _say(f"Client configuration: {work / 'adapter' / 'mcp.json'}")
    raise typer.Exit(0 if ok else 1)


@app.command()
def drift(
    work: Work,
    exe: Annotated[Path | None, typer.Option(help="The new program, if it moved.")] = None,
    launch: Launch = False,
    arg: Args = None,
    sdk_dir: Sdk = None,
    hint: Hint = None,
    confirm: Annotated[
        list[str] | None, typer.Option(help="Settle a doubtful match: OLD=NEW, or OLD= if it is gone.")
    ] = None,
) -> None:
    """Compare the contract with the application as it is now. Changes nothing until `iron accept`."""
    from .discover import discover as run
    from .drift.compare import compare

    contract = load(Contract, work / "contract.json")
    target = exe or Path(contract.app.exe)
    if any("=" not in c for c in confirm or []):
        raise typer.BadParameter("Write --confirm as OLD=NEW, or OLD= if the control is gone.")
    pairs = dict(c.split("=", 1) for c in confirm or [])
    with _session(target, launch, arg) as driver:
        model = _explore(driver, target, False)
    unknown = [k for k in pairs if k not in contract.model.elements()] + [
        v for v in pairs.values() if v and v not in model.elements()
    ]
    if unknown:
        raise typer.BadParameter(f"Not a mapped control: {', '.join(unknown)}")
    policy_file = work / "adapter" / "policy.json"
    policy = load(Policy, policy_file) if policy_file.exists() else Policy()
    report, proposed = compare(contract, model, run(target, sdk_dir, hint), pairs, policy)
    save(report, work / "reports" / "drift.json")
    (work / "reports" / "drift.md").write_text(report.markdown(), encoding="utf-8")
    _say(report.markdown())
    pending = work / "proposed.json"
    if report.verdict == "unchanged" and not report.program_changed:
        pending.unlink(missing_ok=True)
        _say("Nothing to accept.")
        return
    save(proposed, pending)
    _say(f"Review {work / 'reports' / 'drift.md'}, then run: iron accept {work}")
    raise typer.Exit({"unchanged": 0, "compatible": 0, "needs_review": 3, "breaking": 4}[report.verdict])


@app.command()
def accept(work: Work) -> None:
    """Adopt the result of the last `iron drift`. The previous contract is kept in history."""
    from .adapter.generate import generate
    from .drift.compare import DriftReport, carry_policy, withdrawn

    pending = work / "proposed.json"
    if not pending.exists():
        raise typer.BadParameter("Nothing is waiting. Run `iron drift` first.")
    contract, report = load(Contract, pending), load(DriftReport, work / "reports" / "drift.json")
    current = load(Contract, work / "contract.json")
    if contract.revision != current.revision + 1:
        raise typer.BadParameter("The contract has changed since. Run `iron drift` again.")
    doubtful = [m for m in report.matches if m.status == "review"]
    if doubtful:
        pairs = "\n".join(f"  --confirm {m.old}={m.new}" for m in doubtful)
        raise typer.BadParameter(
            f"Settle these first. Run `iron drift` again with each one, leaving out what follows = if the control is "
            f"gone:\n{pairs}"
        )
    for tool in contract.capabilities:
        if now := current.capability(tool.id):  # `iron verify` may have switched it off since the comparison
            tool.enabled, tool.disabled_reason = now.enabled, now.disabled_reason
    policy_file = work / "adapter" / "policy.json"
    ended: list[str] = []
    if policy_file.exists():
        shutil.copyfile(policy_file, work / "history" / f"policy.r{contract.revision - 1}.json")
        before = load(Policy, policy_file)
        ended = withdrawn(before, report.matches, contract)
        save(carry_policy(before, report, contract), policy_file)
    save(contract.model, work / "model.json")
    _store(work, contract)
    generate(contract, work / "adapter")
    pending.unlink()
    _say(f"Contract r{contract.revision} is in use. Run `iron verify {work}` next, and restart any MCP client.")
    for tool in ended:
        _say(f"  Approval withdrawn, its control changed: {tool}")
    if policy_file.exists() and load(Policy, policy_file) != Policy():
        _say(f"  The tools have changed, so what they may do must be confirmed again: iron policy {work} --confirm")


@app.command()
def policy(
    work: Work,
    mode: Annotated[str | None, typer.Option(help="read_only or read_write")] = None,
    approve: Annotated[list[str] | None, typer.Option(help="Allow a tool that needs approval.")] = None,
    block: Annotated[list[str] | None, typer.Option(help="Never allow a tool.")] = None,
    revoke: Annotated[list[str] | None, typer.Option(help="Undo an approval or a block.")] = None,
    confirm: Annotated[bool, typer.Option("--confirm", help="Confirm policy.json as it is.")] = False,
) -> None:
    """Show or change what the adapter may do. Windows asks a person to confirm a change."""
    from .runtime import grants

    folder = work / "adapter"
    contract, asked = load(Contract, folder / "contract.json"), load(Policy, folder / "policy.json")
    digest, given = grants.digest(contract), grants.read(folder)
    # Start from what a person has allowed. Otherwise a line that an agent put in policy.json could ride along.
    allowed = grants.limit(asked, given, digest)
    current = asked if confirm else allowed
    for tool in [*(approve or []), *(block or [])]:
        if not contract.capability(tool):
            raise typer.BadParameter(f"There is no tool '{tool}'. See {folder / 'TOOLS.md'}.")
    gone = set(revoke or [])
    wanted = Policy.model_validate(
        current.model_dump()
        | {
            "mode": mode or current.mode,
            "approved": sorted((set(current.approved) | set(approve or [])) - gone),
            "blocked": sorted((set(allowed.blocked) | set(block or [])) - gone),
        }
    )
    code = 0
    if mode or approve or block or revoke or confirm:
        grant = grants.Grant(contract=digest, policy=wanted)
        stricter = grants.limit(wanted, given, digest) == wanted
        if stricter:  # this needs nobody's leave
            save(wanted, folder / "policy.json")
        if grant != given and (given or not stricter):
            _say("Windows will now ask you to confirm.")
            if grants.confirm(folder, grant):
                save(wanted, folder / "policy.json")
            elif stricter:
                _say("Not confirmed. The change applies, but editing policy.json could undo it.")
            else:
                _say("Not confirmed, so nothing was changed.")
                code = 1
    asked, given = load(Policy, folder / "policy.json"), grants.read(folder)
    allowed = grants.limit(asked, given, digest)
    _say(allowed.model_dump_json(indent=2))
    if allowed.model_dump(exclude={"blocked"}) != asked.model_dump(exclude={"blocked"}):
        why = "The tools have changed since you agreed" if given and given.contract != digest else "Nobody has agreed"
        _say(f"policy.json asks for more. {why}, so it does not count. To agree: iron policy {work} --confirm")
    raise typer.Exit(code)


@app.command()
def call(work: Work, tool: str, args: Annotated[str, typer.Argument(help="JSON arguments")] = "{}") -> None:
    """Call one tool, exactly as an MCP client would."""
    from .runtime.server import engine_for

    try:
        arguments = json.loads(args)
    except json.JSONDecodeError as e:
        raise typer.BadParameter(f"The arguments are not valid JSON: {e}") from e
    result = engine_for(work / "adapter").call(tool, arguments)
    _say(json.dumps(result, indent=2, default=str, ensure_ascii=False))
    raise typer.Exit(0 if result["success"] else 1)


@app.command()
def serve(work: Work) -> None:
    """Run the MCP server on stdin and stdout."""
    from .runtime.server import serve as run

    run(work / "adapter")


@app.command()
def schema(out: Annotated[Path, typer.Option(help="Folder for the files.")] = Path("schemas")) -> None:
    """Write the JSON Schemas of the contract, discovery and policy files."""
    out.mkdir(parents=True, exist_ok=True)
    for cls in (Contract, Discovery, Policy):
        path = out / f"{cls.__name__.lower()}.schema.json"
        path.write_text(json.dumps(cls.model_json_schema(), indent=2) + "\n", encoding="utf-8", newline="\n")
        _say(str(path))


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        app()
    except IronError as e:
        typer.echo(f"{e.name}: {e.message}\n{e.remediation}", err=True)
        sys.exit(2)


if __name__ == "__main__":
    main()
