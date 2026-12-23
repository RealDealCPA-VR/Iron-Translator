"""Compile LegacyLedger v1 and v2 with the C# compiler that ships in Windows."""

import os
import subprocess
from pathlib import Path

HERE = Path(__file__).parent
CSC = Path(os.environ.get("WINDIR", r"C:\Windows")) / r"Microsoft.NET\Framework64\v4.0.30319\csc.exe"


def build(out: Path | None = None) -> dict[str, Path]:
    out = out or HERE / "bin"
    exes = {}
    for version, defines in (("v1", []), ("v2", ["/define:V2"])):
        exe = out / version / "LegacyLedger.exe"
        exe.parent.mkdir(parents=True, exist_ok=True)
        cmd = [str(CSC), "/nologo", "/target:winexe", f"/out:{exe}", *defines, str(HERE / "LegacyLedger.cs")]
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if done.returncode:
            raise RuntimeError(done.stdout + done.stderr)
        exes[version] = exe
    return exes


if __name__ == "__main__":
    for name, path in build().items():
        print(name, path)
