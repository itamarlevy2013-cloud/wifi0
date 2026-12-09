"""MAC vendor lookup (IEEE OUI registry) and device-type heuristics."""

from __future__ import annotations

import re
import threading
import urllib.request
from pathlib import Path

IEEE_URL = "https://standards-oui.ieee.org/oui/oui.txt"

# Small offline fallback, used until the full IEEE registry has been downloaded.
FALLBACK = {
    "B827EB": "Raspberry Pi Foundation",
    "DCA632": "Raspberry Pi Trading",
    "E45F01": "Raspberry Pi Trading",
    "000C29": "VMware",
    "005056": "VMware",
    "080027": "Oracle VirtualBox",
}

_LINE = re.compile(r"^([0-9A-F]{6})\s+\(base 16\)\s+(.+)$")


class VendorDB:
    def __init__(self, cache_path: str | Path):
        self.cache_path = Path(cache_path)
        self.table: dict[str, str] = dict(FALLBACK)
        self._load()

    def _load(self) -> None:
        if not self.cache_path.exists():
            return
        table = dict(FALLBACK)
        with self.cache_path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = _LINE.match(line.strip())
                if m:
                    table[m.group(1)] = _tidy(m.group(2))
        self.table = table

    def ensure_downloaded(self, background: bool = True) -> None:
        if self.cache_path.exists():
            return

        def fetch():
            try:
                req = urllib.request.Request(IEEE_URL, headers={"User-Agent": "shomer-netwatch"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = r.read()
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                self.cache_path.write_bytes(data)
                self._load()
            except Exception:
                pass  # offline is fine: fallback table + "unknown" vendor

        if background:
            threading.Thread(target=fetch, daemon=True).start()
        else:
            fetch()

    def lookup(self, mac: str) -> str | None:
        if is_randomized(mac):
            return None
        return self.table.get(mac.replace(":", "").upper()[:6])


def _tidy(name: str) -> str:
    name = name.strip()
    for suffix in (", Inc.", " Inc.", ", Ltd.", " Co.,Ltd.", " Co., Ltd.", " Corporation",
                   " Corp.", " Limited", " LLC", " GmbH", " Ltd", " Inc", ",Inc"):
        if name.endswith(suffix):
            name = name[: -len(suffix)].rstrip(" ,")
    return name


def normalize_mac(mac: str) -> str | None:
    parts = re.split(r"[:\-.]", mac.strip())
    if len(parts) == 3 and all(len(p) == 4 for p in parts):  # cisco style aabb.ccdd.eeff
        joined = "".join(parts)
        parts = [joined[i:i + 2] for i in range(0, 12, 2)]
    if len(parts) != 6:
        return None
    try:
        octets = [int(p, 16) for p in parts]
    except ValueError:
        return None
    if octets == [0] * 6 or octets == [255] * 6 or octets[0] & 1:  # null / broadcast / multicast
        return None
    return ":".join(f"{o:02x}" for o in octets)


def is_randomized(mac: str) -> bool:
    """Locally-administered bit: phones and laptops use these for privacy."""
    return bool(int(mac[:2], 16) & 0b10)


KIND_RULES = [
    ("phone", r"iphone|android|galaxy|pixel|oneplus|xiaomi|redmi|huawei|oppo|motorola|phone|sm-[a-z]"),
    ("tablet", r"ipad|tab|kindle"),
    ("tv", r"\btv\b|tv-|roku|chromecast|fire-?tv|bravia|appletv|apple-tv|webos|tizen|shield"),
    ("speaker", r"echo|alexa|sonos|homepod|nest-?(mini|audio|hub)|google-?home|speaker"),
    ("printer", r"printer|epson|canon|brother|hp[a-f0-9]{6}|laserjet|officejet|deskjet"),
    ("console", r"playstation|ps[45]|xbox|nintendo|switch"),
    ("camera", r"cam|doorbell|ring|arlo|hikvision|dahua|reolink|wyze"),
    ("computer", r"macbook|imac|mac-?mini|laptop|desktop|-pc\b|^pc-|thinkpad|surface|win-|ubuntu|workstation"),
    ("server", r"raspberry|rpi|pi-?hole|nas|synology|qnap|server|homeassistant|vmware|virtualbox"),
    ("iot", r"esp[_-]?|tasmota|shelly|tuya|hue|lifx|tplink|kasa|meross|smart"),
]


def guess_kind(hostname: str | None, vendor: str | None, *, is_gateway=False, is_self=False) -> str:
    if is_gateway:
        return "router"
    if is_self:
        return "computer"
    hay = f"{hostname or ''} {vendor or ''}".lower()
    for kind, pattern in KIND_RULES:
        if re.search(pattern, hay):
            return kind
    return "unknown"
