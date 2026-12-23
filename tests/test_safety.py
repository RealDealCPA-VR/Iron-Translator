import pytest

from irontranslator.models import Risk
from irontranslator.safety import classify, clean, needs_approval, safe_to_open


@pytest.mark.parametrize(
    ("label", "risk"),
    [
        ("&Delete Client", Risk.DESTRUCTIVE),
        ("Save", Risk.WRITE),
        ("E&xit", Risk.SESSION),
        ("About...", Risk.NAVIGATE),
        ("E-file Return", Risk.EXTERNAL),
        ("Print", Risk.EXTERNAL),
        ("Save and Send", Risk.EXTERNAL),
        ("Frobnicate", Risk.UNKNOWN),
        ("", Risk.UNKNOWN),
        ("Close Year", Risk.DESTRUCTIVE),
        ("Refresh List", Risk.READ),
        ("Submit Report", Risk.EXTERNAL),
        ("Release Settings", Risk.UNKNOWN),  # a harmless noun does not vouch for the verb
        ("Cancel", Risk.NAVIGATE),
        ("Cancel Order", Risk.UNKNOWN),
        ("Close Account", Risk.UNKNOWN),
        ("Reopen Period", Risk.DESTRUCTIVE),
        ("Copy Client", Risk.WRITE),
        ("Noise Filter", Risk.UNKNOWN),
        ("L\u00f6schen", Risk.UNKNOWN),
    ],
)
def test_classify(label, risk):
    assert classify(label) is risk


def test_unknown_fails_closed():
    assert needs_approval(Risk.UNKNOWN)


@pytest.mark.parametrize(
    ("label", "ok"),
    [
        ("Preferences...", True),
        ("Open…\tCtrl+O", True),
        ("Save", False),
        ("Delete All...", False),
        ("Transmit Returns...", False),
        ("Log Out...", False),
        ("Frobnicate...", True),
    ],
)
def test_only_dialog_openers_without_risky_wording_are_explored(label, ok):
    assert safe_to_open(label) is ok


def test_clean():
    assert clean("&Save As...\tCtrl+S") == "Save As"
    assert clean("R&&D:") == "R&D"
