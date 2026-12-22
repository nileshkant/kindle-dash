"""Start a packaged app the way a new user would, and check that it really works.

    python tools/smoke.py <file made by tools/build.py>
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

PORT = "8137"
URL = f"http://127.0.0.1:{PORT}"


def get(path: str) -> bytes:
    with urllib.request.urlopen(URL + path, timeout=30) as r:
        return r.read()


def main() -> None:
    made, home = Path(sys.argv[1]).resolve(), Path(tempfile.mkdtemp(prefix="kd-smoke-"))
    if made.suffix == ".zip":  # as Finder does it, keeping the permissions
        subprocess.run(["ditto", "-x", "-k", str(made), str(home)], check=True)
        exe = home / "Kindle Dash" / "KindleDash"
    elif made.suffix == ".gz":
        with tarfile.open(made) as t:
            t.extractall(home, filter="data")
        exe = home / "KindleDash"
    else:
        exe = made
    env = {k: v for k, v in os.environ.items() if not k.startswith(("KD_", "SSL_", "PYTHON", "XDG_"))}
    env.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / "AppData"), PORT=PORT, KD_NO_BROWSER="1")
    log = open(home / "log.txt", "w+", encoding="utf-8")
    proc = subprocess.Popen([str(exe)], env=env, stdout=log, stderr=subprocess.STDOUT, cwd=str(home))
    try:
        for _ in range(90):
            try:
                health = json.loads(get("/api/health"))
                break
            except OSError:
                assert proc.poll() is None, "it stopped by itself"
                time.sleep(1)
        else:
            raise AssertionError("it never answered")
        print("answers, version", health["app_version"])
        assert b"Kindle Dash" in get("/")
        for screen in ("dashboard", "clock", "daily", "world"):
            assert get(f"/frame.png?preview=1&screen={screen}")[:4] == b"\x89PNG", screen
        assert b"FILE main.lua" in get("/plugin/manifest")
        assert "kindledash.koplugin/main.lua" in zipfile.ZipFile(io.BytesIO(get("/kindle.zip"))).namelist()
        for _ in range(20):  # weather proves that HTTPS certificates and time zones work
            weather = next(s for s in json.loads(get("/api/state"))["status"] if s["kind"] == "weather")
            if weather["state"] != "loading":
                break
            time.sleep(1)
        assert weather["state"] == "ok", weather
        print("weather:", weather["detail"])
        req = urllib.request.Request(URL + "/api/todos", json.dumps({"text": "Saved"}).encode(), {"Content-Type": "application/json"})
        assert urllib.request.urlopen(req, timeout=10).status == 201
        saved = [p for p in home.rglob("config.json")]
        assert len(saved) == 1 and "Saved" in saved[0].read_text(encoding="utf-8"), saved
        print("settings in", saved[0].relative_to(home).as_posix())
        second = subprocess.run([str(exe)], env=env, capture_output=True, text=True, timeout=90)
        assert "already running" in second.stdout, second.stdout + second.stderr
        print("a second start is harmless")
        if len(sys.argv) > 2:
            Path(sys.argv[2]).write_bytes(get("/frame.png?preview=1&screen=dashboard"))
    except BaseException:
        log.flush()
        print("--- its output ---", (home / "log.txt").read_text(encoding="utf-8", errors="replace"), sep="\n")
        raise
    finally:
        if os.name == "nt":  # a one-file app is two processes
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        else:
            proc.terminate()
        proc.wait(20)
        log.close()
    print("ok", made.name, f"{made.stat().st_size / 1e6:.0f} MB")


if __name__ == "__main__":
    main()
