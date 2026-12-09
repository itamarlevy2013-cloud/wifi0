"""Dashboard HTTP server and JSON API (standard library only)."""

from __future__ import annotations

import json
import mimetypes
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .monitor import Monitor

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
MAC_PATH = re.compile(r"^/api/devices/([0-9a-f:]{17})$")


def make_handler(monitor: Monitor):
    store = monitor.store

    class Handler(BaseHTTPRequestHandler):
        server_version = "Shomer"

        def log_message(self, *_):  # keep the console quiet
            pass

        # ------------------------------------------------------------ utils
        def _json(self, data, status=200):
            body = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if not length:
                return {}
            try:
                return json.loads(self.rfile.read(min(length, 65536)))
            except ValueError:
                return {}

        def _same_origin(self) -> bool:
            # Block cross-site writes from other pages open in the browser.
            origin = self.headers.get("Origin")
            return origin is None or origin.split("://", 1)[-1] == self.headers.get("Host")

        # ------------------------------------------------------------- GET
        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/api/state":
                return self._json(monitor.state())
            if path == "/api/speedtest":
                return self._json({**monitor.speed.status(), "history": store.speedtests(20)})
            if path == "/" or path == "/index.html":
                path = "/index.html"
            file = (WEB_DIR / path.lstrip("/")).resolve()
            if WEB_DIR not in file.parents or not file.is_file():
                return self._json({"error": "not found"}, 404)
            data = file.read_bytes()
            self.send_response(200)
            ctype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        # ------------------------------------------------------- mutations
        def do_POST(self):
            if not self._same_origin():
                return self._json({"error": "forbidden"}, 403)
            path = self.path.split("?", 1)[0]
            if path == "/api/speedtest":
                started = monitor.speed.start()
                return self._json({"ok": True, "started": started})
            if path == "/api/scan":
                monitor.request_scan()
                return self._json({"ok": True})
            if path == "/api/devices/trust-all":
                return self._json({"ok": True, "updated": store.trust_all()})
            m = MAC_PATH.match(path)
            if m:
                body = self._body()
                fields = {}
                if "label" in body:
                    label = (body["label"] or "").strip()[:60]
                    fields["label"] = label or None
                if "trusted" in body:
                    fields["trusted"] = 1 if body["trusted"] else 0
                ok = store.update_device(m.group(1), **fields)
                return self._json({"ok": ok}, 200 if ok else 404)
            return self._json({"error": "not found"}, 404)

        def do_DELETE(self):
            if not self._same_origin():
                return self._json({"error": "forbidden"}, 403)
            m = MAC_PATH.match(self.path)
            if not m:
                return self._json({"error": "not found"}, 404)
            return self._json({"ok": store.forget(m.group(1))})

    return Handler


def serve(monitor: Monitor, host: str, port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(monitor))
