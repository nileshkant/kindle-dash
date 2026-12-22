"""Build the downloads for a release into dist/.

    python -m pip install -r requirements.txt -r tools/requirements-build.txt
    python tools/build.py            the app for this computer
    python tools/build.py kindle     the plugin zip, the same on every system
"""

from __future__ import annotations

import os
import platform
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
NOTE = "Kindle Dash {v}\n\nStart the app and leave its window open. Its web page opens by itself: http://localhost:8080/\nHelp: https://github.com/nileshkant/kindle-dash\n"

KINDLE_NOTE = """Kindle Dash for KOReader

1. Plug the Kindle into the computer.
2. Copy the folder "kindledash.koplugin" into koreader/plugins/ on the Kindle.
3. Eject the Kindle, restart KOReader and choose Tools > Kindle Dash > Open the dashboard.

The Kindle finds the Kindle Dash app on the same Wi-Fi by itself, after a few seconds.
For a server elsewhere, enter its address in the same menu, under Computer.
"""


def version() -> str:
    sys.path.insert(0, str(ROOT))
    import server
    return server.VERSION


def kindle() -> Path:
    """There is deliberately no "koreader" folder inside: dragging one onto the Kindle could replace KOReader itself."""
    out = DIST / "KindleDash-Kindle.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("READ ME FIRST.txt", KINDLE_NOTE.replace("\n", "\r\n"))
        for path in sorted((ROOT / "kindle-client/kindledash.koplugin").iterdir()):
            if not path.name.startswith("."):
                z.write(path, f"kindledash.koplugin/{path.name}")
    return out


def app() -> Path:
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower(), platform.machine().lower())
    data = [("web", "web"), ("kindle-client/kindledash.koplugin", "kindle-client/kindledash.koplugin")]
    args = [sys.executable, "-m", "PyInstaller", "--onefile", "--console", "--clean", "--noconfirm", "--log-level", "WARN", "--name", "KindleDash",
            "--distpath", str(DIST / "app"), "--workpath", str(ROOT / "build"), "--specpath", str(ROOT / "build"),
            "--collect-data", "tzdata", "--collect-data", "certifi", "--exclude-module", "tkinter"]
    for src, dst in data:
        args += ["--add-data", f"{ROOT / src}{os.pathsep}{dst}"]
    subprocess.run([*args, str(ROOT / "app.py")], check=True, cwd=ROOT)
    if os.name == "nt":
        out = DIST / f"KindleDash-Windows-{arch}.exe"
        (DIST / "app" / "KindleDash.exe").replace(out)
        return out
    binary = DIST / "app" / "KindleDash"
    note = NOTE.format(v=version()).encode()
    if sys.platform == "darwin":
        out = DIST / f"KindleDash-macOS-{arch}.zip"
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            info = zipfile.ZipInfo("Kindle Dash/KindleDash")
            info.create_system, info.external_attr, info.compress_type = 3, 0o100755 << 16, zipfile.ZIP_DEFLATED
            z.writestr(info, binary.read_bytes())
            z.writestr("Kindle Dash/README.txt", note)
        return out
    out = DIST / f"KindleDash-Linux-{arch}.tar.gz"
    with tarfile.open(out, "w:gz") as t:
        t.add(binary, "KindleDash", filter=lambda i: setattr(i, "uname", "") or setattr(i, "gname", "") or setattr(i, "uid", 0) or setattr(i, "gid", 0) or setattr(i, "mode", 0o755) or i)
    return out


if __name__ == "__main__":
    DIST.mkdir(exist_ok=True)
    print(kindle() if sys.argv[1:] == ["kindle"] else app())
