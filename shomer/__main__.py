"""Command line entry point:  python -m shomer [--demo] [--port 8765] ..."""

from __future__ import annotations

import argparse
import sys
import webbrowser
from pathlib import Path

from .monitor import Monitor
from .server import serve
from .store import Store

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="shomer", description="Watch which devices are on your Wi-Fi.")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--host", default="127.0.0.1",
                   help="address to serve the dashboard on (0.0.0.0 to open it from your phone)")
    p.add_argument("--interval", type=int, default=60, help="seconds between scans (default 60)")
    p.add_argument("--subnet", help="network to scan, e.g. 192.168.1.0/24 (detected automatically)")
    p.add_argument("--webhook", help="URL to POST to when a new device joins (ntfy.sh works)")
    p.add_argument("--db", default=str(DATA / "shomer.db"))
    p.add_argument("--demo", action="store_true", help="simulated network, nothing is scanned")
    p.add_argument("--open", action="store_true", help="open the dashboard in the browser")
    args = p.parse_args(argv)

    if args.demo:
        from .demo import DemoNetwork
        db = DATA / "demo.db"
        for suffix in ("", "-wal", "-shm"):
            Path(f"{db}{suffix}").unlink(missing_ok=True)
        store = Store(db)
        monitor = Monitor(store, DATA, interval=max(10, min(args.interval, 15)), network=DemoNetwork(store))
        monitor.away_after = monitor.interval * 2
        monitor.speed.simulate = True
    else:
        store = Store(args.db)
        monitor = Monitor(store, DATA, interval=args.interval, subnet=args.subnet, webhook=args.webhook)

    monitor.start()
    httpd = serve(monitor, args.host, args.port)
    url = f"http://{'localhost' if args.host in ('127.0.0.1', '0.0.0.0') else args.host}:{args.port}"
    info = monitor.info
    print(f"Shomer {'(demo) ' if args.demo else ''}watching {info.subnet} via {info.iface or '?'}"
          f" · gateway {info.gateway or '?'}")
    print(f"Dashboard: {url}")
    if args.host == "0.0.0.0":
        print("Note: the dashboard has no login. Only expose it on a network you trust.")
    if args.open:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
        sys.exit(0)


if __name__ == "__main__":
    main()
