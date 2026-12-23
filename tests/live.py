"""Shared by the live tests: build and run the example application in a private folder."""

import shutil
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

only_windows = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


def install(folder: Path, version: str) -> Path:
    """Put one release at a fixed path, as an installer or updater would."""
    from build import build

    exe = folder / "app" / "LegacyLedger.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    built = build(folder / "build")[version]
    for _ in range(40):  # Windows keeps a program's file locked briefly after it exits
        try:
            shutil.copyfile(built, exe)
            return exe
        except PermissionError:
            time.sleep(0.05)
    raise PermissionError(exe)


@contextmanager
def running(exe: Path, *args: str):
    import psutil

    from irontranslator.drivers.uia import UiaDriver

    driver = UiaDriver.launch(exe, list(args))
    try:
        yield driver
    finally:
        if psutil.pid_exists(driver.pid):
            process = psutil.Process(driver.pid)
            process.kill()
            process.wait(5)


def iron(*args: str):
    """The command line, in this process: starting Python for every step would triple the test's time."""
    from typer.testing import CliRunner

    from irontranslator.cli import app

    result = CliRunner().invoke(app, [str(a) for a in args])
    if result.exception and not isinstance(result.exception, SystemExit):
        raise result.exception
    return result
