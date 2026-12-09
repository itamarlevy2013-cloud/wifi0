"""MCP server (stdio) that lets Claude see and manage the devices on your network.

Implements the small part of the Model Context Protocol that tools need, with no
dependencies: initialize, tools/list, tools/call, ping.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

from . import __version__
from .monitor import Monitor, snapshot
from .store import Store

ROOT = Path(__file__).resolve().parent.parent
DB = Path(os.environ.get("SHOMER_DB", ROOT / "data" / "shomer.db"))
DASHBOARD = os.environ.get("SHOMER_URL", "http://127.0.0.1:8765")

TOOLS = [
    {
        "name": "network_status",
        "description": "Summary of the home network: how many devices are online, how many are new in the "
                       "last 24 hours, how many have not been reviewed, and when the last scan ran.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_devices",
        "description": "List devices seen on the network with name, IP, MAC, vendor, type, whether they are "
                       "online now, whether the owner has approved them, and first/last seen times.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "filter": {"type": "string", "enum": ["all", "online", "offline", "new", "unreviewed"],
                           "description": "new = first seen in the last 24 hours. Default: all."},
            },
        },
    },
    {
        "name": "recent_activity",
        "description": "Timeline of devices joining, leaving and appearing for the first time.",
        "inputSchema": {
            "type": "object",
            "properties": {"hours": {"type": "number", "description": "How far back to look. Default 24."}},
        },
    },
    {
        "name": "scan_now",
        "description": "Scan the network right away and report what changed.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "speed_test",
        "description": "Run an internet speed test (download, upload in Mbps; ping and jitter in ms) from the "
                       "computer running Shomer, takes about 20 seconds. Also returns recent past results.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "label_device",
        "description": "Give a device a friendly name, and/or mark it as approved (trusted) or not.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mac": {"type": "string", "description": "Device MAC address, e.g. aa:bb:cc:dd:ee:ff"},
                "label": {"type": "string", "description": "Friendly name. Empty string clears it."},
                "trusted": {"type": "boolean", "description": "true to approve the device."},
            },
            "required": ["mac"],
        },
    },
]


def _when(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else None


def _device(d: dict) -> dict:
    return {
        "name": d["name"] or "Unknown device", "mac": d["mac"], "ip": d["ip"], "vendor": d["vendor"],
        "model": d.get("model"),
        "hostname": d["hostname"], "type": d["kind"], "online": bool(d["online"]),
        "approved": bool(d["trusted"]), "private_mac": bool(d["randomized"]),
        "first_seen": _when(d["first_seen"]), "last_seen": _when(d["last_seen"]),
        "hours_online_last_24h": sum(d["presence"]),
    }


class Tools:
    def __init__(self):
        self.store = Store(DB)

    def network_status(self, **_):
        s = snapshot(self.store)
        return {"network": s["network"], "mode": s["mode"], **s["stats"],
                "last_scan": _when((s["scan"] or {}).get("at")),
                "dashboard": DASHBOARD}

    def list_devices(self, filter="all", **_):
        devices = snapshot(self.store)["devices"]
        day = time.time() - 86400
        keep = {
            "online": lambda d: d["online"], "offline": lambda d: not d["online"],
            "new": lambda d: d["first_seen"] >= day, "unreviewed": lambda d: not d["trusted"],
        }.get(filter, lambda d: True)
        return [_device(d) for d in devices if keep(d)]

    def recent_activity(self, hours=24, **_):
        events = self.store.events(since=time.time() - float(hours) * 3600, limit=500)
        return [{"time": _when(e["ts"]), "event": e["type"], "mac": e["mac"], "ip": e["ip"],
                 "device": e["label"] or e["hostname"] or e["vendor"] or "Unknown device"} for e in events]

    def scan_now(self, **_):
        before = (self.store.get_meta("last_scan") or {}).get("at", 0)
        try:  # the dashboard is running: ask it to scan and wait for the result
            req = urllib.request.Request(f"{DASHBOARD}/api/scan", data=b"{}", method="POST")
            urllib.request.urlopen(req, timeout=3).close()
            for _ in range(40):
                time.sleep(0.5)
                if (self.store.get_meta("last_scan") or {}).get("at", 0) > before:
                    break
            result = {"scanned_by": "dashboard"}
        except OSError:  # no dashboard: scan from here
            monitor = Monitor(self.store, DB.parent, interval=60)
            result = {"scanned_by": "mcp", **monitor.scan_once()}
        since = before or time.time() - 120
        result["changes"] = self.recent_activity(hours=(time.time() - since) / 3600 + 0.01)
        result["status"] = self.network_status()
        return result

    def speed_test(self, **_):
        from .speedtest import SpeedTest
        result = SpeedTest(on_done=lambda r, ts: self.store.add_speedtest(r, ts)).run_blocking()
        history = [{"time": _when(t["ts"]), "download_mbps": t["down"], "upload_mbps": t["up"],
                    "ping_ms": t["ping"]} for t in self.store.speedtests(6)[1:]]
        return {"download_mbps": result["down"], "upload_mbps": result["up"], "ping_ms": result["ping"],
                "jitter_ms": result["jitter"], "server": result["server"], "previous": history}

    def label_device(self, mac, label=None, trusted=None, **_):
        fields = {}
        if label is not None:
            fields["label"] = label.strip() or None
        if trusted is not None:
            fields["trusted"] = int(bool(trusted))
        if not self.store.update_device(mac.lower().strip(), **fields):
            raise ValueError(f"No device with MAC {mac}, or nothing to change")
        return {"ok": True, "device": mac}


def main() -> None:
    tools = Tools()
    out = sys.stdout

    def send(msg):
        out.write(json.dumps(msg, ensure_ascii=False) + "\n")
        out.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue
        method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if mid is None:  # notification
            continue
        if method == "initialize":
            result = {
                "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "shomer", "version": __version__},
                "instructions": "Tools for watching the devices on the user's home Wi-Fi network.",
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            name = params.get("name")
            fn = getattr(tools, name, None) if name in {t["name"] for t in TOOLS} else None
            if fn is None:
                send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"Unknown tool {name}"}})
                continue
            try:
                data = fn(**(params.get("arguments") or {}))
                result = {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=1)}]}
            except Exception as exc:
                result = {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Unknown method {method}"}})
            continue
        send({"jsonrpc": "2.0", "id": mid, "result": result})


if __name__ == "__main__":
    main()
