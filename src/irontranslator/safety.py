"""Decide what a control does from its wording. Anything not recognised is UNKNOWN, which fails closed."""

from __future__ import annotations

import re

from .models import Risk

# These words settle the matter wherever they stand in a label, most dangerous first.
_ANYWHERE: list[tuple[Risk, str]] = [
    (
        Risk.EXTERNAL,
        r"send|transmit|e-?file|submit|upload|publish|pay|payments?|transfer|fax|e-?mail to|print|post to|sync|"
        r"purchase|buy|order now|export to web|share|refund|disburse|wire",
    ),
    (
        Risk.DESTRUCTIVE,
        r"delete|remove|erase|purge|void|wipe|reset|format|overwrite|discard|drop|uninstall|terminate|"
        r"clear all|restore|rollback|reverse|(?:close|open|reopen) (?:year|period|month|quarter)",
    ),
    (Risk.SESSION, r"exit|quit|log ?(out|off)|sign ?(out|off)|switch user|shut ?down|restart|sign ?in|log ?in"),
]
# These count only as the first word. "Report" is harmless in "Report Options" and not in "Release Report", and
# no list of verbs is ever complete, so a label that starts with an unlisted word is unknown.
_FIRST: list[tuple[Risk, str]] = [
    (
        Risk.WRITE,
        r"save|apply|ok|update|add|create|insert|import|post|commit|edit|modify|rename|paste|cut|copy|undo|redo|"
        r"write|record|new|duplicate|merge|assign|approve|yes|finish|enter|replace|set",
    ),
    (
        Risk.NAVIGATE,
        r"about|help|view|show|preferences|options|settings|properties|open|next|previous|details|"
        r"reports?|find|search|filter|preview|browse|select|(?:cancel|close|no|back)$",
    ),
    (Risk.READ, r"refresh|reload|balance|summary|list|history|status|calculate"),
]
_RULES = [(risk, re.compile(rf"\b(?:{words})\b", re.I)) for risk, words in _ANYWHERE]
_RULES += [(risk, re.compile(rf"(?:{words})(?!\w)", re.I)) for risk, words in _FIRST]

SIGN_IN = re.compile(r"\b(sign|log) ?[io]n\b|\bpassword\b|\bauthenticat|\bcredential", re.I)

SEVERITY = [Risk.READ, Risk.NAVIGATE, Risk.WRITE, Risk.UNKNOWN, Risk.SESSION, Risk.EXTERNAL, Risk.DESTRUCTIVE]
_NEEDS_APPROVAL = {Risk.DESTRUCTIVE, Risk.EXTERNAL, Risk.SESSION, Risk.UNKNOWN}


def classify(label: str) -> Risk:
    text = clean(label)
    for risk, rule in _RULES[: len(_ANYWHERE)]:
        if rule.search(text):
            return risk
    return next((risk for risk, rule in _RULES[len(_ANYWHERE) :] if rule.match(text)), Risk.UNKNOWN)


def clean(label: str) -> str:
    """Drop accelerator marks, trailing punctuation and shortcut text."""
    text = label.replace("&&", "\0").replace("&", "").replace("\0", "&").split("\t")[0]
    return re.sub(r"[\s:.…]+$", "", text).strip()


def opens_dialog(label: str) -> bool:
    """The Windows convention: an ellipsis means the command asks for more before it does anything."""
    return label.split("\t")[0].rstrip().endswith(("...", "…"))


def safe_to_open(label: str) -> bool:
    """May exploration use this control? Only to open a dialog, and never one with risky wording."""
    return opens_dialog(label) and classify(label) not in {Risk.DESTRUCTIVE, Risk.EXTERNAL, Risk.SESSION}


def needs_approval(risk: Risk) -> bool:
    return risk in _NEEDS_APPROVAL
