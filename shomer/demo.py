"""A simulated home network, so the dashboard can be explored without scanning anything."""

from __future__ import annotations

import random
import time

from .oui import guess_kind, is_randomized
from .scanner import NetworkInfo
from .store import Store

# mac, ip, hostname, vendor, label, trusted, chance of being online at any moment
HOUSEHOLD = [
    ("74:83:c2:1a:40:01", "192.168.1.1", "gateway", "Ubiquiti", "נתב ראשי", 1, 1.0),
    ("a4:83:e7:52:9c:10", "192.168.1.12", "MacBook-Pro", "Apple", "מחשב נייד — עבודה", 1, 0.8),
    ("3e:91:7d:20:b4:6a", "192.168.1.23", "iPhone", None, "טלפון — אמא", 1, 0.85),
    ("6a:0f:31:c8:52:e1", "192.168.1.24", "Galaxy-S24", None, "טלפון — אבא", 1, 0.8),
    ("f0:ef:86:3b:11:9d", "192.168.1.31", "LGwebOSTV", "LG Electronics", "טלוויזיה — סלון", 1, 0.55),
    ("44:65:0d:8e:7a:02", "192.168.1.34", "echo-kitchen", "Amazon Technologies", "רמקול — מטבח", 1, 1.0),
    ("dc:a6:32:07:5e:44", "192.168.1.40", "pihole", "Raspberry Pi Trading", "Pi-hole", 1, 1.0),
    ("30:05:5c:9a:12:7b", "192.168.1.52", "BRW30055C9A127B", "Brother Industries", "מדפסת", 1, 0.9),
    ("70:9e:29:f1:c0:3d", "192.168.1.61", "PS5-1A2B", "Sony Interactive Entertainment", "PlayStation", 1, 0.3),
    ("9c:8e:cd:14:aa:58", "192.168.1.70", "doorbell", "Amcrest", "מצלמת כניסה", 1, 1.0),
    ("b2:4c:91:e0:3f:17", "192.168.1.88", "DESKTOP-8KQ2M1", None, None, 1, 0.6),
    ("ac:bc:32:77:01:5c", "192.168.1.90", "iPad", "Apple", "אייפד — ילדים", 1, 0.45),
]

VISITORS = [
    ("d2:1e:5b:73:09:c4", "192.168.1.117", None, None),
    ("24:0a:c4:3a:91:f2", "192.168.1.122", "ESP_3A91F2", "Espressif"),
    ("5a:77:e2:10:9b:3e", "192.168.1.131", "Galaxy-A54", None),
    ("8e:22:f9:4c:61:d0", "192.168.1.140", None, None),
]


class DemoNetwork:
    def __init__(self, store: Store):
        self.info = NetworkInfo(iface="wlan0", self_ip="192.168.1.12", self_mac="a4:83:e7:52:9c:10",
                                subnet="192.168.1.0/24", gateway="192.168.1.1")
        self.meta = {m: (ip, host, vendor) for m, ip, host, vendor, *_ in HOUSEHOLD}
        self.meta.update({m: (ip, host, vendor) for m, ip, host, vendor in VISITORS})
        self.chance = {m: c for m, *_, c in HOUSEHOLD}
        self.online = {m for m in self.chance if random.random() < self.chance[m]}
        self.online |= {HOUSEHOLD[2][0], HOUSEHOLD[1][0]}
        self.pending_visitors = [v[0] for v in VISITORS[2:]]
        self.scans = 0
        self._seed(store)

    def _seed(self, store: Store) -> None:
        now = time.time()
        hour = int(now // 3600)
        rnd = random.Random(7)
        for mac, ip, host, vendor, label, trusted, chance in HOUSEHOLD:
            first = now - rnd.uniform(9, 40) * 86400
            store.upsert_device(dict(
                mac=mac, ip=ip, hostname=host, vendor=vendor, label=label, trusted=trusted,
                kind=guess_kind(host, vendor, is_gateway=ip == self.info.gateway),
                randomized=int(is_randomized(mac)), online=int(mac in self.online), first_seen=first,
                last_seen=now if mac in self.online else now - rnd.uniform(1, 6) * 3600,
            ))
            hours = [h for h in range(hour - 23, hour) if rnd.random() < chance or chance == 1.0]
            for h in hours:
                store.mark_presence([mac], h * 3600 + 1)
            # a few join/leave events for the timeline
            if chance < 1.0:
                for _ in range(rnd.randint(1, 3)):
                    t = now - rnd.uniform(0.5, 22) * 3600
                    store.add_event(mac, rnd.choice(["join", "leave"]), ip, t)

        # two recent unknown arrivals waiting for review
        for (mac, ip, host, vendor), ago in zip(VISITORS[:2], (14 * 60, 2.3 * 3600)):
            t = now - ago
            store.upsert_device(dict(
                mac=mac, ip=ip, hostname=host, vendor=vendor, trusted=0, online=1,
                kind=guess_kind(host, vendor), randomized=int(is_randomized(mac)),
                first_seen=t, last_seen=t,
            ))
            store.add_event(mac, "new", ip, t)
            for h in range(int(t // 3600), hour):
                store.mark_presence([mac], h * 3600 + 1)
            self.online.add(mac)
        for days_ago, down, up, ping in ((6.2, 471.3, 96.2, 8.4), (4.9, 388.0, 91.5, 9.1), (3.1, 455.6, 94.8, 7.9),
                                         (1.8, 212.4, 88.1, 14.6), (0.9, 492.7, 97.3, 8.0), (0.12, 468.9, 95.1, 8.6)):
            store.add_speedtest({"down": down, "up": up, "ping": ping, "jitter": 1.2, "server": "TLV"},
                                now - days_ago * 86400)
        store.prune()

    def scan(self) -> dict[str, str]:
        self.scans += 1
        for mac, chance in self.chance.items():
            if chance < 1.0 and random.random() < 0.12:
                if mac in self.online:
                    self.online.discard(mac)
                else:
                    self.online.add(mac)
        if self.pending_visitors and self.scans % 6 == 0:
            self.online.add(self.pending_visitors.pop(0))
        return {m: self.meta[m][0] for m in self.online}

    def hostnames(self, found: dict[str, str]) -> dict[str, str]:
        return {self.meta[m][0]: self.meta[m][1] for m in found if self.meta[m][1]}

    def vendor(self, mac: str) -> str | None:
        return self.meta.get(mac, (None, None, None))[2]
