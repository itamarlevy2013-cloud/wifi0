"""Discovers devices on the local network.

How it works (no root, no extra packages):
  1. Work out the local subnet and default gateway.
  2. Send a tiny UDP datagram to every address in the subnet. The OS has to
     resolve each address with ARP first, so every device that is on the
     network answers at the link layer, even phones that ignore ping.
  3. Read the OS neighbour (ARP) table.
If scapy is installed and the process runs as root, a real ARP sweep is used
instead, which is faster and more precise.
"""

from __future__ import annotations

import ipaddress
import os
import platform
import re
import socket
import struct
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from .oui import normalize_mac

SYSTEM = platform.system()
MAX_HOSTS = 1024


@dataclass
class NetworkInfo:
    iface: str | None
    self_ip: str
    self_mac: str | None
    subnet: str
    gateway: str | None


@dataclass
class Seen:
    ip: str
    mac: str


# ------------------------------------------------------------------ network
def local_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is sent
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def _linux_routes():
    routes = []
    try:
        with open("/proc/net/route") as fh:
            next(fh)
            for line in fh:
                f = line.split()
                dest, gw, mask = (socket.inet_ntoa(struct.pack("<L", int(x, 16))) for x in (f[1], f[2], f[7]))
                routes.append((f[0], dest, gw, mask))
    except OSError:
        pass
    return routes


def _run(cmd: list[str], timeout=5) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def detect_network(subnet_override: str | None = None) -> NetworkInfo:
    ip = local_ip()
    iface = gateway = None
    subnet = None

    if SYSTEM == "Linux":
        for name, dest, gw, mask in _linux_routes():
            if dest == "0.0.0.0" and gateway is None:
                gateway, iface = gw, name
        for name, dest, gw, mask in _linux_routes():
            if gw == "0.0.0.0" and dest != "0.0.0.0":
                net = ipaddress.ip_network(f"{dest}/{mask}", strict=False)
                if ipaddress.ip_address(ip) in net:
                    subnet, iface = str(net), name
    elif SYSTEM == "Darwin":
        out = _run(["route", "-n", "get", "default"])
        m = re.search(r"gateway:\s*(\S+)", out)
        gateway = m.group(1) if m else None
        m = re.search(r"interface:\s*(\S+)", out)
        iface = m.group(1) if m else None
        if iface:
            m = re.search(r"inet \S+ netmask (0x[0-9a-f]+)", _run(["ifconfig", iface]))
            if m:
                mask = socket.inet_ntoa(struct.pack(">L", int(m.group(1), 16)))
                subnet = str(ipaddress.ip_network(f"{ip}/{mask}", strict=False))
    elif SYSTEM == "Windows":
        out = _run(["route", "print", "-4", "0.0.0.0"])
        m = re.search(r"0\.0\.0\.0\s+0\.0\.0\.0\s+(\d+\.\d+\.\d+\.\d+)", out)
        gateway = m.group(1) if m else None

    if subnet_override:
        subnet = str(ipaddress.ip_network(subnet_override, strict=False))
    if not subnet:
        subnet = str(ipaddress.ip_network(f"{ip}/24", strict=False))

    return NetworkInfo(iface=iface, self_ip=ip, self_mac=_self_mac(iface), subnet=subnet, gateway=gateway)


def _self_mac(iface: str | None) -> str | None:
    if iface and SYSTEM == "Linux":
        try:
            with open(f"/sys/class/net/{iface}/address") as fh:
                return normalize_mac(fh.read())
        except OSError:
            pass
    node = uuid.getnode()
    if (node >> 40) & 1:  # uuid fell back to a random number
        return None
    return normalize_mac(":".join(f"{(node >> s) & 0xff:02x}" for s in range(40, -1, -8)))


def hosts(subnet: str) -> list[str]:
    net = ipaddress.ip_network(subnet, strict=False)
    if net.num_addresses > MAX_HOSTS + 2:  # keep big networks sane: scan the /22 around us
        net = ipaddress.ip_network(f"{local_ip()}/22", strict=False)
    return [str(h) for h in net.hosts()]


# --------------------------------------------------------------------- scan
def _poke(addresses: list[str]) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    for addr in addresses:
        try:
            sock.sendto(b"\x00", (addr, 9))  # discard port
        except OSError:
            pass
    sock.close()


def _read_neighbours() -> list[Seen]:
    seen: list[Seen] = []
    if SYSTEM == "Linux":
        out = _run(["ip", "neigh", "show"])
        if out:
            for line in out.splitlines():
                m = re.match(r"(\d+\.\d+\.\d+\.\d+) .*lladdr (\S+) .*\b(REACHABLE|STALE|DELAY|PERMANENT)\b", line)
                if m:
                    seen.append(Seen(m.group(1), m.group(2)))
        else:
            try:
                with open("/proc/net/arp") as fh:
                    next(fh)
                    for line in fh:
                        f = line.split()
                        if len(f) >= 4 and f[2] != "0x0":
                            seen.append(Seen(f[0], f[3]))
            except OSError:
                pass
    else:
        out = _run(["arp", "-a"] if SYSTEM == "Windows" else ["arp", "-an"])
        for line in out.splitlines():
            m = re.search(r"(\d+\.\d+\.\d+\.\d+)\)?\s+(?:at\s+)?([0-9a-fA-F]{1,2}(?:[:-][0-9a-fA-F]{1,2}){5})", line)
            if m and "incomplete" not in line:
                seen.append(Seen(m.group(1), m.group(2)))
    return seen


def _scapy_scan(subnet: str) -> list[Seen] | None:
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return None
    try:
        from scapy.all import ARP, Ether, srp  # type: ignore
    except Exception:
        return None
    answered, _ = srp(Ether(dst="ff:ff:ff:ff:ff:ff") / ARP(pdst=subnet), timeout=2, retry=1, verbose=False)
    return [Seen(r.psrc, r.hwsrc) for _, r in answered]


def scan(info: NetworkInfo) -> dict[str, str]:
    """Returns {mac: ip} for every device currently on the network."""
    net = ipaddress.ip_network(info.subnet, strict=False)
    found = _scapy_scan(info.subnet)
    if found is None:
        addrs = hosts(info.subnet)
        _poke(addrs)
        time.sleep(1.2)
        _poke(addrs)  # second pass catches devices waking from power-save
        time.sleep(1.8)
        found = _read_neighbours()

    result: dict[str, str] = {}
    for s in found:
        mac = normalize_mac(s.mac)
        try:
            in_net = ipaddress.ip_address(s.ip) in net
        except ValueError:
            in_net = False
        if mac and in_net:
            result[mac] = s.ip
    if info.self_mac:
        result[info.self_mac] = info.self_ip
    return result


# ---------------------------------------------------------------- hostnames
_pool = ThreadPoolExecutor(max_workers=16)


def _rdns(ip: str) -> str | None:
    try:
        name = socket.gethostbyaddr(ip)[0]
    except (OSError, UnicodeError):
        return None
    if not name or name == ip:
        return None
    for suffix in (".lan", ".local", ".home", ".localdomain", ".home.arpa", ".router"):
        if name.lower().endswith(suffix):
            name = name[: -len(suffix)]
    return name


def resolve_hostnames(ips: list[str], timeout: float = 3.0) -> dict[str, str]:
    futures = {ip: _pool.submit(_rdns, ip) for ip in ips}
    deadline = time.time() + timeout
    out = {}
    for ip, fut in futures.items():
        try:
            name = fut.result(timeout=max(0.05, deadline - time.time()))
        except Exception:
            name = None
        if name:
            out[ip] = name
    return out
