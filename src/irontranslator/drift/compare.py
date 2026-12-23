"""Compare a contract with the application as it is now, and carry the contract over to the new version.

Matching is fuzzy here, and only here. A confident match keeps the old key, so tool names and arguments do
not change for callers. A doubtful one is reported for a person to confirm, and its tools stay off."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Literal

from ..identify import slug
from ..mapping.build import approval_needed, build_contract
from ..models import AppModel, Contract, Discovery, Element, Model, Policy, now

HEAL, REVIEW, MARGIN = 0.70, 0.50, 0.08
_PREFIX = re.compile(r"^(txt|lbl|btn|cmd|cbo|cmb|chk|lst|lv|dg|dgv|grd|tab|rb|opt|num|dt|frm|pnl|mnu)_")


class Match(Model):
    old: str
    new: str = ""
    status: Literal["same", "healed", "review", "missing"]
    score: float = 1.0
    changes: list[str] = []


class ToolChange(Model):
    tool: str
    change: Literal["added", "removed", "inputs_removed", "inputs_added", "relocated"]
    detail: str = ""
    breaking: bool = False


class DriftReport(Model):
    app: str
    from_version: str
    to_version: str
    checked_at: str = now()
    program_changed: bool
    verdict: Literal["unchanged", "compatible", "needs_review", "breaking"] = "unchanged"
    matches: list[Match] = []
    added: list[str] = []
    tools: list[ToolChange] = []
    sdk_added: list[str] = []
    sdk_removed: list[str] = []
    approvals_withdrawn: list[str] = []
    notes: list[str] = []

    def markdown(self) -> str:
        out = [f"# Drift: {self.app} {self.from_version} -> {self.to_version}", "", f"Verdict: **{self.verdict}**", ""]
        out += [f"> {n}\n" for n in self.notes]
        moved = [m for m in self.matches if m.status != "same"]
        if moved:
            out += [
                "## Controls",
                "",
                "| Mapped control | Now | Status | Score | What changed |",
                "|---|---|---|---|---|",
            ]
            out += [
                f"| `{m.old}` | `{m.new or '-'}` | {m.status} | {m.score:.2f} | {'; '.join(m.changes)} |" for m in moved
            ]
            out.append("")
        if self.tools:
            out += ["## Tools", ""]
            out += [
                f"- `{t.tool}`: {t.change}{' - ' + t.detail if t.detail else ''}"
                f"{' **(breaking)**' if t.breaking else ''}"
                for t in self.tools
            ] + [""]
        for title, items in (
            ("New controls", self.added),
            ("SDK members added", self.sdk_added),
            ("SDK members removed", self.sdk_removed),
            ("Approvals withdrawn when accepted", self.approvals_withdrawn),
        ):
            if items:
                out += [f"## {title}", "", *(f"- `{i}`" for i in items[:100]), ""]
        return "\n".join(out)


def similarity(a: str, b: str) -> float:
    a, b = (_PREFIX.sub("", slug(x) + "_").strip("_") for x in (a, b))
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    ta, tb = set(a.split("_")), set(b.split("_"))
    shared = len(ta & tb)
    words = 0.5 * shared / len(ta | tb) + 0.5 * shared / min(len(ta), len(tb))
    spelling = SequenceMatcher(None, a, b).ratio()  # "reports" and "reporting", but not "memo" and "email"
    return max(words, spelling if spelling > 0.7 else 0.0)


def score(old: Element, new: Element, screens: dict[str, str]) -> float:
    if old.role != new.role:
        return 0.0
    parts: list[tuple[float, float]] = []
    if old.automation_id or new.automation_id:
        parts.append((0.35, similarity(old.automation_id, new.automation_id)))
    if old.label or new.label:
        parts.append((0.35, similarity(old.label, new.label)))
    same_place = screens.get(new.screen) == old.screen
    if old.role == "MenuItem":
        place = similarity(" ".join(old.container), " ".join(new.container))
    else:
        place = 1.0 if same_place else 0.3
    parts.append((0.2, place))
    if old.rect and new.rect:
        parts.append((0.1, max(0.0, 1 - 4 * (abs(old.rect[0] - new.rect[0]) + abs(old.rect[1] - new.rect[1])))))
    if old.columns or new.columns:
        a, b = set(old.columns), set(new.columns)
        parts.append((0.35, len(a & b) / len(a | b)))
    return sum(w * s for w, s in parts) / sum(w for w, _ in parts)


def _match_screens(old: AppModel, new: AppModel) -> dict[str, str]:
    """new screen id -> old screen id"""
    pairs = []
    for n in new.screens:
        for o in old.screens:
            if n.kind != o.kind:
                continue
            a = {(e.role, e.automation_id or e.label) for e in n.elements}
            b = {(e.role, e.automation_id or e.label) for e in o.elements}
            overlap = len(a & b) / len(a | b) if a | b else 0.0
            pairs.append((1.0 if n.kind == "main" else 0.5 * similarity(n.title, o.title) + 0.5 * overlap, n.id, o.id))
    out: dict[str, str] = {}
    for s, n, o in sorted(pairs, reverse=True):
        if s >= 0.4 and n not in out and o not in out.values():
            out[n] = o
    return out


def match(old: AppModel, new: AppModel, confirmed: dict[str, str] | None = None) -> tuple[list[Match], dict[str, str]]:
    screens = _match_screens(old, new)
    olds, news = old.elements(), new.elements()
    pairs: dict[str, tuple[str, float, float]] = {}
    ranked = sorted(
        ((score(o, n, screens), ok, nk) for ok, o in olds.items() for nk, n in news.items() if o.role == n.role),
        reverse=True,
    )
    best: dict[str, list[float]] = {}
    for s, ok, _ in ranked:
        best.setdefault(ok, []).append(s)
    taken = set((confirmed or {}).values())
    for s, ok, nk in ranked:
        if ok in pairs or nk in taken or s < REVIEW or ok in (confirmed or {}):
            continue
        runner_up = best[ok][1] if len(best[ok]) > 1 else 0.0
        pairs[ok] = (nk, s, s - runner_up)
        taken.add(nk)
    result = []
    for ok, o in olds.items():
        if confirmed and ok in confirmed:
            n = news[confirmed[ok]]
            result.append(
                Match(old=ok, new=n.key, status="healed", changes=["confirmed by the operator", *_changes(o, n)])
            )
            continue
        if ok not in pairs:
            result.append(Match(old=ok, status="missing", score=round(best.get(ok, [0.0])[0], 3)))
            continue
        nk, s, margin = pairs[ok]
        n = news[nk]
        changes = _changes(o, n)
        if not changes:
            status = "same"
        elif s >= HEAL and margin >= MARGIN and o.risk == n.risk:
            status = "healed"  # the wording still means the same thing, and nothing else comes close
        else:
            status = "review"
        result.append(Match(old=ok, new=nk, status=status, score=round(s, 3), changes=changes))
    return result, screens


def _changes(o: Element, n: Element) -> list[str]:
    out = [
        f"{f}: '{getattr(o, f)}' -> '{getattr(n, f)}'"
        for f in ("automation_id", "label")
        if getattr(o, f) != getattr(n, f)
    ]
    if o.risk != n.risk:
        out.append(f"risk: {o.risk} -> {n.risk}")
    if o.container != n.container:
        out.append(f"container: {'/'.join(o.container)} -> {'/'.join(n.container)}")
    if o.columns != n.columns:
        out.append(f"columns: {o.columns} -> {n.columns}")
    if o.options != n.options:
        gone, new = set(o.options) - set(n.options), set(n.options) - set(o.options)
        out.append(f"options: {len(gone)} removed, {len(new)} added")
    return out


def compare(
    contract: Contract,
    model: AppModel,
    discovery: Discovery | None = None,
    confirmed: dict[str, str] | None = None,
    policy: Policy | None = None,
) -> tuple[DriftReport, Contract]:
    """The report, and the contract to use if the operator accepts it."""
    matches, screens = match(contract.model, model, confirmed)
    proposed = _rebase(contract, model, matches, screens, discovery or contract.discovery)
    changed = {
        m.old
        for m in matches
        if m.status in {"healed", "review"}
        and any(not c.startswith(("options", "columns", "container")) for c in m.changes)
    }
    report = DriftReport(
        app=contract.app.name,
        from_version=contract.app.version,
        to_version=model.app.version,
        checked_at=now(),
        program_changed=contract.app.sha256 != model.app.sha256,
        matches=matches,
        added=sorted(set(model.elements()) - {m.new for m in matches}),
        tools=_tool_changes(contract, proposed, changed),
        approvals_withdrawn=[
            a for a in (policy.approved if policy else []) if not (c := proposed.capability(a)) or c.anchor in changed
        ],
    )
    known = {s.entry[-1].element for s in contract.model.screens if s.kind == "dialog"}
    back = {m.new: m.old for m in matches}
    report.notes = [
        f"'{x['label']}' could not be opened this time ({x['reason']}), so its screen looks removed. "
        "Run the comparison again before accepting."
        for x in model.skipped
        if back.get(x["element"]) in known
    ]
    report.notes += [n for n in model.notes if "incomplete" in n]
    if discovery and contract.discovery:
        before, after = _sdk_surface(contract.discovery), _sdk_surface(discovery)
        report.sdk_added, report.sdk_removed = sorted(after - before), sorted(before - after)
    review = any(m.status == "review" for m in matches)
    if any(t.breaking for t in report.tools) or report.sdk_removed:
        report.verdict = "breaking"
    elif review:
        report.verdict = "needs_review"
    elif report.tools or report.added or any(m.status != "same" for m in matches) or report.sdk_added:
        report.verdict = "compatible"
    return report, proposed


def _sdk_surface(d: Discovery) -> set[str]:
    return {
        f"{f.name}: {m.interface}.{m.name}({', '.join(p.type for p in m.params)})"
        for f in d.findings
        for m in f.members
    } | {f.id for f in d.findings if f.kind == "com"}


def _rebase(
    contract: Contract, model: AppModel, matches: list[Match], screens: dict[str, str], discovery: Discovery | None
) -> Contract:
    olds = contract.model.elements()
    alias = {m.new: m.old for m in matches if m.status in {"same", "healed"}}
    doubtful = {m.new for m in matches if m.status == "review"}
    fresh = model.model_copy(deep=True)
    reserved = {s.id for s in contract.model.screens}
    renamed = {s.id: screens.get(s.id) or (f"{s.id}_new" if s.id in reserved else s.id) for s in fresh.screens}
    taken = set(alias.values())
    final: dict[str, str] = {}
    for key in model.elements():
        name, n = alias.get(key, key), 2
        while key not in alias and (name in taken or name in olds):
            name, n = f"{key}~{n}", n + 1  # a new control must not inherit an old control's key
        taken.add(name)
        final[key] = name
    for s in fresh.screens:
        s.id, s.parent = renamed[s.id], renamed.get(s.parent, s.parent)
        params = {olds[alias[e.key]].param for e in s.elements if e.key in alias}
        for step in s.entry:
            step.element = final.get(step.element, step.element)
        for e in s.elements:
            known = alias.get(e.key)
            if known:
                e.param = olds[known].param
            elif e.param in params:
                e.param = next(f"{e.param}_{i}" for i in range(2, 999) if f"{e.param}_{i}" not in params)
            e.key, e.screen = final[e.key], s.id
    out = build_contract(fresh, discovery)
    out.revision = contract.revision + 1
    before = {(c.kind, c.backend, c.anchor): c for c in contract.capabilities}
    names = {c.id for c in contract.capabilities}
    pending = {final[k] for k in doubtful}
    used: set[str] = set()
    for cap in out.capabilities:
        old = before.get((cap.kind, cap.backend, cap.anchor))
        if old:
            cap.id = old.id
            cap.enabled, cap.disabled_reason = old.enabled, old.disabled_reason
        elif cap.id in names:
            cap.id = f"{cap.id}_v{out.revision}"  # never reuse a tool name for something else
        while cap.id in used:
            cap.id += "_2"
        used.add(cap.id)
        waiting = [s.element for s in cap.steps if s.element in pending]
        if waiting:
            cap.enabled, cap.disabled_reason = False, f"waiting for review of {', '.join(waiting)}"
    return out.seal()


def _tool_changes(old: Contract, new: Contract, moved: set[str]) -> list[ToolChange]:
    out = []
    for c in old.capabilities:
        n = new.capability(c.id)
        if n is None or (c.enabled and not n.enabled):
            out.append(
                ToolChange(
                    tool=c.id,
                    change="removed",
                    breaking=c.enabled,
                    detail=n.disabled_reason if n else "its control is gone",
                )
            )
            continue
        a, b = set(c.input_schema.get("properties", {})), set(n.input_schema.get("properties", {}))
        if a - b:
            out.append(ToolChange(tool=c.id, change="inputs_removed", detail=", ".join(sorted(a - b)), breaking=True))
        if b - a:
            out.append(ToolChange(tool=c.id, change="inputs_added", detail=", ".join(sorted(b - a))))
        touched = {s.element for s in c.steps} & moved
        if touched:
            out.append(ToolChange(tool=c.id, change="relocated", detail=f"{len(touched)} control(s) re-matched"))
    known = {c.id for c in old.capabilities}
    out += [
        ToolChange(tool=c.id, change="added", detail=c.disabled_reason) for c in new.capabilities if c.id not in known
    ]
    return out


def carry_policy(policy: Policy, report: DriftReport, contract: Contract) -> Policy:
    """Approval was given to a particular control. If that control was re-matched, ask again."""
    keep = [
        a
        for a in policy.approved
        if a not in report.approvals_withdrawn and (c := contract.capability(a)) and approval_needed(c)
    ]
    return policy.model_copy(update={"approved": keep})
