"""MAC vendor lookup (IEEE OUI registry) and device-type heuristics."""

from __future__ import annotations

import gzip
import re
from pathlib import Path

DATA_FILE = Path(__file__).resolve().parent / "data" / "oui.tsv.gz"


class VendorDB:
    """MAC prefix -> manufacturer, from the IEEE OUI registry bundled with the app (no network needed)."""

    def __init__(self, extra_path: str | Path | None = None):
        self.table: dict[str, str] = {}
        try:
            with gzip.open(DATA_FILE, "rt", encoding="utf-8") as fh:
                for line in fh:
                    prefix, _, name = line.rstrip("\n").partition("\t")
                    if name:
                        self.table[prefix] = name
        except OSError:
            pass
        # Optional: a newer oui.txt from https://standards-oui.ieee.org/oui/oui.txt placed in data/
        if extra_path and Path(extra_path).exists():
            with Path(extra_path).open(encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    m = _LINE.match(line.strip())
                    if m:
                        self.table[m.group(1)] = _tidy(m.group(2))

    def lookup(self, mac: str) -> str | None:
        if is_randomized(mac):
            return None
        return self.table.get(mac.replace(":", "").upper()[:6])


_LINE = re.compile(r"^([0-9A-F]{6})\s+\(base 16\)\s+(.+)$")


ALIASES = {"Hon Hai Precision": "Foxconn", "Hon Hai Precision Ind": "Foxconn", "Amazon Technologies": "Amazon",
           "Liteon Technology": "Lite-On", "Murata Manufacturing": "Murata", "AzureWave Technology": "AzureWave"}
TRAILING = ("Technologies", "Technology", "Systems", "Electronics", "Communications", "Corporate",
            "International", "Industrial", "Holdings", "Group", "Co", "Ind", "Mobile")


def _tidy(name: str) -> str:
    name = name.strip()
    for suffix in (", Inc.", " Inc.", ", Ltd.", " Co.,Ltd.", " Co., Ltd.", " Co.,Ltd", " Corporation",
                   " Corp.", " Limited", " LLC", " GmbH", " Ltd", " Inc", ",Inc", " AG", " S.A.", " B.V."):
        if name.endswith(suffix):
            name = name[: -len(suffix)].rstrip(" ,.")
    name = name.rstrip(" ,.")
    if name in ALIASES:
        return ALIASES[name]
    words = name.split()
    while len(words) > 1 and words[-1].rstrip(".,") in TRAILING:
        words.pop()
    name = " ".join(words).rstrip(" ,.")
    return ALIASES.get(name, name)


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
    ("tv", r"\btv\b|webos|oled|nanocell|qned|bravia|tv-|roku|chromecast|fire-?tv|bravia|appletv|apple-tv|webos|tizen|shield"),
    ("speaker", r"echo|alexa|sonos|homepod|nest-?(mini|audio|hub)|google-?home|speaker"),
    ("printer", r"printer|epson|canon|brother|hp[a-f0-9]{6}|laserjet|officejet|deskjet"),
    ("console", r"playstation|ps[45]|xbox|nintendo|switch"),
    ("camera", r"cam|doorbell|ring|arlo|hikvision|dahua|reolink|wyze"),
    ("computer", r"desktop-|laptop-|macbook|imac|mac-?mini|laptop|desktop|-pc\b|^pc-|thinkpad|surface|win-|ubuntu|workstation"),
    ("server", r"raspberry|rpi|pi-?hole|nas|synology|qnap|server|homeassistant|vmware|virtualbox"),
    ("router", r"arcadyan|sagemcom|technicolor|zyxel|netgear|mikrotik|ubiquiti|eero|deco|mesh|extender|repeater"),
    ("computer", r"intel corporate|realtek|liteon|azurewave|dell|lenovo|asustek|micro-star|gigabyte|hewlett|hp inc|hon hai|foxconn"),
    ("iot", r"esp[_-]?|espressif|sonoff|itead|tasmota|shelly|tuya|hue|lifx|tplink|kasa|meross|smart"),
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
