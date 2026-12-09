"""Scan loop: turns raw scans into devices, join/leave events and alerts."""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from pathlib import Path

from . import scanner
from .oui import VendorDB, guess_kind, is_randomized
from .store import Store


class Monitor:
    def __init__(self, store: Store, data_dir: Path, *, interval: int = 60, subnet: str | None = None,
                 webhook: str | None = None, network=None):
        self.store = store
        self.interval = max(10, interval)
        self.away_after = max(180, self.interval * 3)
        self.webhook = webhook
        self.vendors = VendorDB(data_dir / "oui.txt")
        self.network = network  # demo network, or None for the real one
        self.info = network.info if network else scanner.detect_network(subnet)
        self.scanning = False
        self.last_error: str | None = None
        from .speedtest import SpeedTest
        self.speed = SpeedTest(on_done=lambda r, ts: self.store.add_speedtest(r, ts))
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self.store.set_meta("network", self.info.__dict__)
        self.store.set_meta("mode", "demo" if network else "live")

    # ---------------------------------------------------------------- loop
    def start(self) -> None:
        self._backfill()
        threading.Thread(target=self._loop, daemon=True, name="scanner").start()

    def _backfill(self) -> None:
        """Fill in vendor/type for devices saved before the vendor list was available."""
        for d in self.store.devices():
            vendor = d["vendor"] or self.vendors.lookup(d["mac"])
            kind = d["kind"]
            if kind in (None, "unknown"):
                kind = guess_kind(d["hostname"], vendor, is_gateway=d["ip"] == self.info.gateway,
                                  is_self=d["mac"] == self.info.self_mac)
            if vendor != d["vendor"] or kind != d["kind"]:
                self.store.upsert_device(dict(mac=d["mac"], vendor=vendor, kind=kind))
        if not self.store.get_meta("auto_trusted"):  # once: approve this computer and the router
            for d in self.store.devices():
                if d["mac"] == self.info.self_mac or d["ip"] == self.info.gateway:
                    self.store.update_device(d["mac"], trusted=1)
            self.store.set_meta("auto_trusted", True)

    def request_scan(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        while True:
            try:
                self.scan_once()
                self.last_error = None
            except Exception as exc:  # keep running whatever happens
                self.last_error = f"{type(exc).__name__}: {exc}"
            self._wake.wait(self.interval)
            self._wake.clear()

    # ---------------------------------------------------------------- scan
    def scan_once(self) -> dict:
        with self._lock:
            self.scanning = True
            started = time.time()
            try:
                found = self.network.scan() if self.network else scanner.scan(self.info)
                names = self.network.hostnames(found) if self.network else \
                    scanner.resolve_hostnames(list(found.values()))
                details = {} if self.network else self._probe(found)
                summary = self._apply(found, names, started, details)
            finally:
                self.scanning = False
            self.store.set_meta("last_scan", {"at": time.time(), "duration": round(time.time() - started, 2),
                                              "found": len(found)})
            return summary

    def _probe(self, found: dict[str, str]) -> dict:
        """Ask devices for their model. Every 10 minutes, or straight away when something new appears."""
        from .probe import probe
        known = {d["mac"] for d in self.store.devices()}
        due = time.time() - (self.store.get_meta("last_probe") or 0) > 600
        if not due and not (set(found) - known):
            return {}
        try:
            result = probe(found, self.info.subnet)
        except Exception:
            return {}
        self.store.set_meta("last_probe", time.time())
        return result

    def _apply(self, found: dict[str, str], names: dict[str, str], now: float, details: dict | None = None) -> dict:
        known = {d["mac"]: d for d in self.store.devices()}
        new, joined, left = [], [], []
        details = details or {}

        for mac, ip in found.items():
            dev = known.get(mac)
            info = details.get(ip, {})
            hostname = names.get(ip) or (dev or {}).get("hostname") or info.get("friendly")
            model = info.get("model") or (dev or {}).get("model")
            vendor = self.vendors.lookup(mac) or (dev or {}).get("vendor")
            if self.network:
                vendor = self.network.vendor(mac) or vendor
            kind = guess_kind(f"{hostname or ''} {model or ''}", vendor, is_gateway=ip == self.info.gateway,
                              is_self=mac == self.info.self_mac)
            if dev is None:
                record = dict(mac=mac, ip=ip, hostname=hostname, vendor=vendor, model=model, kind=kind,
                              randomized=int(is_randomized(mac)), online=1,
                              # your own computer and the router are obviously yours
                              trusted=int(mac == self.info.self_mac or ip == self.info.gateway),
                              first_seen=now, last_seen=now)
                self.store.upsert_device(record)
                self.store.add_event(mac, "new", ip, now)
                new.append(record)
            else:
                if not dev["online"]:
                    self.store.add_event(mac, "join", ip, now)
                    joined.append(dev)
                self.store.upsert_device(dict(
                    mac=mac, ip=ip, hostname=hostname, vendor=vendor, model=model, online=1, last_seen=now,
                    kind=kind if model and not dev["model"] else
                    dev["kind"] if dev["kind"] not in (None, "unknown") else kind,
                ))

        for mac, dev in known.items():
            if mac not in found and dev["online"] and now - dev["last_seen"] > self.away_after:
                self.store.upsert_device(dict(mac=mac, online=0))
                self.store.add_event(mac, "leave", dev["ip"], now)
                left.append(dev)

        self.store.mark_presence(found.keys(), now)
        if new:
            self._notify(new)
        if int(now) % 3600 < self.interval:
            self.store.prune()
        return {"found": len(found), "new": [d["mac"] for d in new],
                "joined": [d["mac"] for d in joined], "left": [d["mac"] for d in left]}

    def _notify(self, devices: list[dict]) -> None:
        if not self.webhook:
            return
        payload = {"event": "new_device", "devices": [
            {k: d.get(k) for k in ("mac", "ip", "hostname", "vendor", "kind")} for d in devices]}
        text = "New device on your network: " + ", ".join(
            f"{d.get('hostname') or d.get('vendor') or d['mac']} ({d['ip']})" for d in devices)

        def send():
            try:
                if "ntfy" in self.webhook:
                    req = urllib.request.Request(self.webhook, data=text.encode(), headers={"Title": "Shomer"})
                else:
                    req = urllib.request.Request(self.webhook, data=json.dumps(payload).encode(),
                                                 headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=10).close()
            except Exception:
                pass

        threading.Thread(target=send, daemon=True).start()

    # --------------------------------------------------------------- state
    def state(self) -> dict:
        return snapshot(self.store, interval=self.interval, scanning=self.scanning, error=self.last_error)


def snapshot(store: Store, *, interval=None, scanning=False, error=None, event_limit=80) -> dict:
    now = time.time()
    hour_now = int(now // 3600)
    presence = store.presence(24)
    devices = []
    for d in store.devices():
        hours = presence.get(d["mac"], set())
        d["presence"] = [int(h in hours) for h in range(hour_now - 23, hour_now + 1)]
        d["name"] = d["label"] or d["hostname"] or d["vendor"] or None
        devices.append(d)
    devices.sort(key=lambda d: (-d["online"], d["trusted"], -(d["last_seen"] or 0)))

    day_ago = now - 86400
    return {
        "now": now,
        "mode": store.get_meta("mode", "live"),
        "network": store.get_meta("network", {}),
        "scan": {**(store.get_meta("last_scan") or {}), "interval": interval,
                 "scanning": scanning, "error": error},
        "stats": {
            "online": sum(d["online"] for d in devices),
            "total": len(devices),
            "new_24h": sum(d["first_seen"] >= day_ago for d in devices),
            "unreviewed": sum(not d["trusted"] for d in devices),
        },
        "devices": devices,
        "events": store.events(limit=event_limit),
        "speedtests": store.speedtests(20),
    }
