"""Asks devices what they are: model and friendly name.

  * UPnP / SSDP  — TVs, routers, mesh points, printers, consoles, media boxes, NAS.
                   Each answers with a description file holding friendlyName / manufacturer / modelName.
  * mDNS device-info — Apple devices (and some others) publish model=..., e.g. "MacBookPro18,3".
"""

from __future__ import annotations

import ipaddress
import re
import socket
import struct
import time
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from .names import _collect, _dns_query, _read_name

_pool = ThreadPoolExecutor(max_workers=8)

GENERIC_WORDS = {"router", "gateway", "wireless", "wifi", "wi-fi", "wlan", "internet", "device", "unknown", "upnp",
                 "igd", "basic", "mediarenderer", "mediaserver", "media", "renderer", "server", "dmr", "dms",
                 "ssdp", "linux", "model", "default", "home", "access", "point", "ap", "the", "a", "network"}


class _Generic:
    @staticmethod
    def match(text: str) -> bool:
        words = re.findall(r"[a-z\-]+", text.lower())
        return not words or all(w in GENERIC_WORDS for w in words)


GENERIC = _Generic()


# ------------------------------------------------------------------ UPnP
def _ssdp_locations(timeout: float) -> dict[str, list[str]]:
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
           "MX: 2\r\nST: ssdp:all\r\n\r\n").encode()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    out: dict[str, list[str]] = {}
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.setblocking(False)
        for _ in range(2):
            try:
                sock.sendto(msg, ("239.255.255.250", 1900))
            except OSError:
                pass

        def parse(data, ip):
            m = re.search(rb"(?im)^location:\s*(\S+)", data)
            if m:
                loc = m.group(1).decode("ascii", "ignore")
                if loc not in out.setdefault(ip, []):
                    out[ip].append(loc)
            return None

        _collect(sock, timeout, parse)
    finally:
        sock.close()
    return out


def _text(root, tag):
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] == tag and el.text and el.text.strip():
            return el.text.strip()
    return None


def _describe(ip: str, url: str) -> dict | None:
    if urlparse(url).hostname != ip:  # only ever talk to the device that answered
        return None
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "shomer"}), timeout=2) as r:
            data = r.read(256 * 1024)
        root = ET.fromstring(data)
    except Exception:
        return None
    info = {k: _text(root, k) for k in ("friendlyName", "manufacturer", "modelName", "modelNumber", "deviceType")}
    return info if any(info.values()) else None


def upnp_info(ips: set[str], timeout: float = 2.5) -> dict[str, dict]:
    locations = {ip: locs for ip, locs in _ssdp_locations(timeout).items() if ip in ips}
    futures = {ip: [_pool.submit(_describe, ip, u) for u in locs[:4]] for ip, locs in locations.items()}
    out = {}
    for ip, futs in futures.items():
        best = None
        for f in futs:
            try:
                info = f.result(timeout=4)
            except Exception:
                info = None
            if info and (best is None or (info.get("modelName") and not best.get("modelName"))):
                best = info
        if best:
            out[ip] = best
    return out


def _model_from_upnp(info: dict) -> str | None:
    name, number, maker = info.get("modelName"), info.get("modelNumber"), info.get("manufacturer")
    if name and GENERIC.match(name):
        name = None
    if number and (re.fullmatch(r"[vV]?[\d.]+", number) or GENERIC.match(number) or (name and number in name)
                   or len(number) > 30):
        number = None
    model = " ".join(p for p in (name, number) if p)
    if not model:
        return None
    if maker:
        brand = maker.split()[0].rstrip(",.")
        if brand.lower() not in model.lower() and len(brand) > 1:
            model = f"{brand} {model}"
    return model[:60]


def _friendly(info: dict, model: str | None) -> str | None:
    name = (info.get("friendlyName") or "").strip()
    if not name or GENERIC.match(name) or (model and name.lower() in model.lower()) \
            or re.fullmatch(r"[0-9a-f:\-]{12,}", name.lower()):
        return None
    if re.fullmatch(r"[\d.:\- ]+|uuid:.*", name):
        return None
    return name[:60]


# ----------------------------------------------------------------- mDNS
def _records(data: bytes):
    """Yields (type, rdata_offset, rdlen) for every record in a DNS message."""
    qd, an, ns, ar = struct.unpack(">HHHH", data[4:12])
    off = 12
    for _ in range(qd):
        _, off = _read_name(data, off)
        off += 4
    for _ in range(an + ns + ar):
        _, off = _read_name(data, off)
        rtype, _, _, rdlen = struct.unpack(">HHIH", data[off: off + 10])
        off += 10
        yield rtype, off, rdlen
        off += rdlen


def _parse_device_info(data: bytes):
    """-> ("model", value) if a TXT record carries model=, else ("instance", ptr target) or None."""
    instance = None
    try:
        for rtype, off, rdlen in _records(data):
            if rtype == 16:  # TXT
                p, end = off, off + rdlen
                while p < end:
                    n = data[p]
                    entry = data[p + 1: p + 1 + n].decode("utf-8", "replace")
                    if entry.lower().startswith("model="):
                        return ("model", entry[6:])
                    p += 1 + n
            elif rtype == 12 and instance is None:  # PTR
                instance = _read_name(data, off)[0]
    except (struct.error, IndexError):
        pass
    return ("instance", instance) if instance else None


def _ask(queries: dict[str, bytes], timeout: float) -> dict:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("", 0))
        sock.setblocking(False)
        for ip, q in queries.items():
            try:
                sock.sendto(q, (ip, 5353))
            except OSError:
                pass
        return _collect(sock, timeout, lambda data, ip: _parse_device_info(data))
    finally:
        sock.close()


def mdns_models(ips: set[str], timeout: float = 1.5) -> dict[str, str]:
    """Asks each device for its _device-info._tcp record (Apple publishes model=... there)."""
    q = _dns_query("_device-info._tcp.local", 12)
    first = _ask({ip: q for ip in ips}, timeout)
    models = {ip: v for ip, (kind, v) in first.items() if kind == "model"}
    follow = {ip: _dns_query(v, 16) for ip, (kind, v) in first.items() if kind == "instance"}
    if follow:
        models.update({ip: v for ip, (kind, v) in _ask(follow, timeout).items() if kind == "model"})
    return models


APPLE = [  # model identifier prefix -> readable family
    ("MacBookPro", "MacBook Pro"), ("MacBookAir", "MacBook Air"), ("MacBook", "MacBook"),
    ("Macmini", "Mac mini"), ("MacStudio", "Mac Studio"), ("MacPro", "Mac Pro"), ("iMac", "iMac"),
    ("AppleTV", "Apple TV"), ("AudioAccessory", "HomePod"), ("iPhone", "iPhone"), ("iPad", "iPad"),
    ("Mac", "Mac"),
]


def readable_model(model: str) -> str:
    for prefix, family in APPLE:
        if model.startswith(prefix) and re.fullmatch(rf"{prefix}\d+,\d+", model):
            return f"{family} ({model})"
    return model


# ----------------------------------------------------------------- all
def probe(found: dict[str, str], subnet: str) -> dict[str, dict]:
    """Returns {ip: {"model": ..., "friendly": ...}} for devices that told us something."""
    net = ipaddress.ip_network(subnet, strict=False)
    ips = {ip for ip in found.values() if ipaddress.ip_address(ip) in net}
    out: dict[str, dict] = {}
    start = time.time()
    upnp = _pool.submit(upnp_info, ips)
    mdns = _pool.submit(mdns_models, ips)
    try:
        for ip, info in upnp.result(timeout=10).items():
            model = _model_from_upnp(info)
            out[ip] = {"model": model, "friendly": _friendly(info, model)}
    except Exception:
        pass
    try:
        for ip, model in mdns.result(timeout=max(1, 10 - (time.time() - start))).items():
            out.setdefault(ip, {})["model"] = readable_model(model)
    except Exception:
        pass
    return out
