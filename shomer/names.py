"""Finds device names on the local network without any setup.

Three sources, tried together:
  * mDNS (Bonjour)  — iPhones, iPads, Macs, many Android phones, printers, smart speakers.
  * NetBIOS         — Windows computers and many NAS boxes.
  * Reverse DNS     — names the router hands out over DHCP (works on many home routers).
"""

from __future__ import annotations

import re
import select
import socket
import struct
import time
from concurrent.futures import ThreadPoolExecutor

_pool = ThreadPoolExecutor(max_workers=16)

SUFFIXES = (".local", ".lan", ".home", ".localdomain", ".home.arpa", ".router", ".domain", ".ht.home")


def clean(name: str | None, ip: str) -> str | None:
    if not name:
        return None
    name = name.strip().rstrip(".")
    low = name.lower()
    for suffix in SUFFIXES:
        if low.endswith(suffix):
            name, low = name[: -len(suffix)], low[: -len(suffix)]
    # ignore generated names such as "192-168-1-5" or "dhcp-192-168-1-5"
    if not name or re.search(r"\d+[-.]\d+[-.]\d+[-.]\d+", name) or name == ip:
        return None
    if low in ("localhost", "unknown", "android", "espressif", "*"):
        return None
    return name


# --------------------------------------------------------------- mDNS
def _dns_query(qname: str, qtype: int) -> bytes:
    parts = [p.encode("utf-8")[:63] for p in qname.split(".") if p]
    labels = b"".join(bytes([len(p)]) + p for p in parts) + b"\x00"
    return struct.pack(">HHHHHH", 0, 0, 1, 0, 0, 0) + labels + struct.pack(">HH", qtype, 1)


def _read_name(buf: bytes, off: int) -> tuple[str, int]:
    labels, jumped, end, hops = [], False, off, 0
    while off < len(buf) and hops < 40:
        n = buf[off]
        if n == 0:
            off += 1
            break
        if n & 0xC0 == 0xC0:
            if not jumped:
                end = off + 2
            off = ((n & 0x3F) << 8) | buf[off + 1]
            jumped, hops = True, hops + 1
            continue
        labels.append(buf[off + 1: off + 1 + n].decode("utf-8", "replace"))
        off += 1 + n
    return ".".join(labels), (end if jumped else off)


def _ptr_answer(buf: bytes) -> str | None:
    try:
        qd, an, ns, ar = struct.unpack(">HHHH", buf[4:12])
        off = 12
        for _ in range(qd):
            _, off = _read_name(buf, off)
            off += 4
        for _ in range(an + ns + ar):
            _, off = _read_name(buf, off)
            rtype, _, _, rdlen = struct.unpack(">HHIH", buf[off: off + 10])
            off += 10
            if rtype == 12:  # PTR
                return _read_name(buf, off)[0]
            off += rdlen
    except (struct.error, IndexError):
        pass
    return None


def mdns_names(ips: list[str], timeout: float = 1.5) -> dict[str, str]:
    """Asks each device 'what is your name?' over mDNS (unicast reply to our port)."""
    out: dict[str, str] = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("", 0))
        sock.setblocking(False)
        for ip in ips:
            q = _dns_query(".".join(reversed(ip.split("."))) + ".in-addr.arpa", 12)
            for dest in ((ip, 5353), ("224.0.0.251", 5353)):
                try:
                    sock.sendto(q, dest)
                except OSError:
                    pass
        out = _collect(sock, timeout, lambda data, ip: _ptr_answer(data))
    finally:
        sock.close()
    # with the multicast copy, replies come from the device itself; key by sender
    return {ip: n for ip, n in out.items() if ip in ips}


# ------------------------------------------------------------ NetBIOS
_NBSTAT = struct.pack(">HHHHHH", 0x5348, 0, 1, 0, 0, 0) + b"\x20" + \
    b"".join(bytes([0x41 + (c >> 4), 0x41 + (c & 0xF)]) for c in b"*" + b"\x00" * 15) + b"\x00" + \
    struct.pack(">HH", 0x21, 1)


def _nb_name(data: bytes) -> str | None:
    try:
        off = 12 + 34 + 10  # header, name, type/class/ttl/rdlength
        count = data[off]
        off += 1
        for i in range(count):
            entry = data[off + i * 18: off + i * 18 + 18]
            name, suffix, flags = entry[:15].decode("ascii", "replace").strip(), entry[15], \
                struct.unpack(">H", entry[16:18])[0]
            if suffix == 0x00 and not flags & 0x8000 and name:
                return name
    except (IndexError, struct.error):
        pass
    return None


def netbios_names(ips: list[str], timeout: float = 1.2) -> dict[str, str]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setblocking(False)
        for ip in ips:
            try:
                sock.sendto(_NBSTAT, (ip, 137))
            except OSError:
                pass
        return _collect(sock, timeout, lambda data, ip: _nb_name(data))
    finally:
        sock.close()


def _collect(sock, timeout, parse) -> dict[str, str]:
    out: dict[str, str] = {}
    deadline = time.time() + timeout
    while (left := deadline - time.time()) > 0:
        try:
            ready, _, _ = select.select([sock], [], [], left)
        except (OSError, ValueError):
            break
        if not ready:
            break
        try:
            data, (ip, _) = sock.recvfrom(4096)
        except OSError:
            continue  # e.g. Windows reports ICMP "port unreachable" as an error here
        name = parse(data, ip)
        if name and ip not in out:
            out[ip] = name
    return out


# --------------------------------------------------------- reverse DNS
def _rdns(ip: str) -> str | None:
    try:
        return socket.gethostbyaddr(ip)[0]
    except (OSError, UnicodeError):
        return None


def resolve(ips: list[str], timeout: float = 3.0) -> dict[str, str]:
    """Best name for each IP: mDNS first, then NetBIOS, then the router's DNS."""
    rdns = {ip: _pool.submit(_rdns, ip) for ip in ips}
    mdns = _pool.submit(mdns_names, ips)
    nb = _pool.submit(netbios_names, ips)
    deadline = time.time() + timeout

    def get(fut, default):
        try:
            return fut.result(timeout=max(0.05, deadline - time.time()))
        except Exception:
            return default

    found_m, found_n = get(mdns, {}), get(nb, {})
    out = {}
    for ip in ips:
        for name in (found_m.get(ip), found_n.get(ip), get(rdns[ip], None)):
            name = clean(name, ip)
            if name:
                out[ip] = name
                break
    return out
