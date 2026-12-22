"""Who may use this server when "Only my devices" is on.

Trusted: this computer, and devices signed in to the same Tailscale account. A paired Kindle gets a key
of its own that opens only the few addresses the plugin needs. Everyone else is refused.
"""

from __future__ import annotations

import ipaddress
import json
import os
import shutil
import subprocess
import threading
import time
from typing import Any

KINDLE_ROUTES = {"/frame.png", "/api/poll", "/api/version", "/api/touch", "/api/config", "/plugin/manifest", "/plugin/file"}
KINDLE_SETTINGS = {"theme"}  # what the plugin's menu can change
_CLI = ("/opt/homebrew/bin/tailscale", "/usr/local/bin/tailscale", "/usr/bin/tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
        "C:/Program Files/Tailscale/tailscale.exe")


def tailscale_status() -> dict[str, Any]:
    """`tailscale status --json`, or {} when Tailscale is missing or not running."""
    cli = shutil.which("tailscale") or next((p for p in _CLI if os.access(p, os.X_OK)), None)
    if not cli:
        return {}
    try:
        done = subprocess.run([cli, "status", "--json"], capture_output=True, timeout=5, env={**os.environ, "TAILSCALE_BE_CLI": "1"})
        got = json.loads(done.stdout)
        return got if isinstance(got, dict) and got.get("BackendState") == "Running" else {}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


class Access:
    def __init__(self, status: Any = tailscale_status) -> None:
        self._status = status
        self._lock = threading.Lock()
        self._at = 0.0
        self.name = ""                      # this computer's Tailscale name
        self.own: frozenset[str] = frozenset()    # this computer's Tailscale addresses
        self.peers: dict[str, str] = {}     # address -> name, only devices of the same account

    def refresh(self, older_than: float = 0.0) -> None:
        with self._lock:
            if time.monotonic() - self._at < older_than and self._at:
                return
            raw = self._status()
            me = raw.get("Self") or {}
            self.name = str(me.get("DNSName") or "").rstrip(".")
            self.own = frozenset(me.get("TailscaleIPs") or [])
            self.peers = {ip: str(p.get("HostName") or ip) for p in (raw.get("Peer") or {}).values()
                          if me.get("UserID") and p.get("UserID") == me["UserID"] and not p.get("Tags") and not p.get("Expired")
                          for ip in p.get("TailscaleIPs") or []}
            self._at = time.monotonic()

    def trusted(self, client: str, local: str, proxied: bool = False) -> bool:
        """`client` connected to our address `local`. A proxy hides who is really asking, so it earns nothing."""
        if proxied:
            return False
        try:
            if ipaddress.ip_address(client).is_loopback or client == local:
                return True
        except ValueError:
            return False
        # Being in Tailscale's address range proves nothing: some Wi-Fi networks use the same range. The
        # connection must have come in on our Tailscale address, from a device Tailscale says is ours.
        if local in self.own and client in self.peers:
            return True
        if client.startswith("100."):
            self.refresh(older_than=10)  # a phone that has only just joined
            return local in self.own and client in self.peers
        return False
