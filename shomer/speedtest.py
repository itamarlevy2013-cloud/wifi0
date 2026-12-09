"""Internet speed test against Cloudflare's speed test endpoints (the ones speed.cloudflare.com uses).

Measures, from the computer running Shomer:
  * latency (ping) and jitter  — small requests over one kept-alive connection
  * download                   — several parallel streams for a fixed time
  * upload                     — several parallel uploads for a fixed time
"""

from __future__ import annotations

import http.client
import os
import statistics
import threading
import time
from urllib.parse import urlparse

BASE = os.environ.get("SHOMER_SPEEDTEST_URL", "https://speed.cloudflare.com")
STREAMS = 4
DURATION = 8.0          # seconds per direction
CHUNK = 64 * 1024
DOWN_BYTES = 25_000_000  # per request
UP_BYTES = 4_000_000     # per request
UP_BLOCK = os.urandom(CHUNK)


def _conn(timeout=10) -> http.client.HTTPConnection:
    u = urlparse(BASE)
    cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    return cls(u.hostname, u.port, timeout=timeout)


def _path(p: str) -> str:
    return (urlparse(BASE).path.rstrip("/") or "") + p


HEADERS = {"User-Agent": "shomer-speedtest", "Accept-Encoding": "identity"}


class SpeedTest:
    """Runs one test in a background thread; `status()` can be polled for live progress."""

    def __init__(self, on_done=None, simulate=False):
        self.on_done = on_done
        self.simulate = simulate
        self._lock = threading.Lock()
        self._reset()

    def _reset(self):
        self.running = False
        self.phase = None           # ping | download | upload | done | error
        self.progress = 0.0         # 0..1 for the whole test
        self.result = {"ping": None, "jitter": None, "down": None, "up": None, "server": None}
        self.error = None
        self.started = None

    # ------------------------------------------------------------ public
    def start(self) -> bool:
        with self._lock:
            if self.running:
                return False
            self._reset()
            self.running, self.started = True, time.time()
        threading.Thread(target=self._run, daemon=True, name="speedtest").start()
        return True

    def run_blocking(self) -> dict:
        self.start()
        while self.running:
            time.sleep(0.2)
        if self.error:
            raise RuntimeError(self.error)
        return dict(self.result)

    def status(self) -> dict:
        return {"running": self.running, "phase": self.phase, "progress": round(self.progress, 3),
                "result": dict(self.result), "error": self.error}

    # ------------------------------------------------------------- steps
    def _run(self):
        if self.simulate:
            return self._run_simulated()
        try:
            self.phase = "ping"
            self._ping()
            self.phase = "download"
            self.result["down"] = self._transfer(self._download_worker, 0.1)
            self.phase = "upload"
            self.result["up"] = self._transfer(self._upload_worker, 0.55)
            self.progress, self.phase = 1.0, "done"
            if self.on_done:
                self.on_done(dict(self.result), self.started)
        except Exception as exc:
            self.phase, self.error = "error", _friendly_error(exc)
        finally:
            self.running = False

    def _run_simulated(self):
        """Demo mode: plausible numbers, no network."""
        import random
        target = {"down": random.uniform(380, 520), "up": random.uniform(80, 110)}
        self.phase, self.result["server"] = "ping", "TLV"
        for i in range(10):
            time.sleep(0.12)
            self.progress = 0.01 * (i + 1)
        self.result["ping"], self.result["jitter"] = round(random.uniform(6, 11), 1), round(random.uniform(0.6, 2.5), 1)
        for key, base in (("down", 0.1), ("up", 0.55)):
            self.phase = "download" if key == "down" else "upload"
            for i in range(40):
                time.sleep(0.1)
                ramp = min(1.0, (i + 1) / 12)
                self.result[key] = round(target[key] * ramp * random.uniform(0.95, 1.03), 1)
                self.progress = base + 0.45 * (i + 1) / 40
            self.result[key] = round(target[key], 1)
        self.progress, self.phase, self.running = 1.0, "done", False
        if self.on_done:
            self.on_done(dict(self.result), self.started)

    def _ping(self, count=10):
        conn = _conn()
        samples = []
        try:
            for i in range(count + 1):
                t0 = time.perf_counter()
                conn.request("GET", _path("/__down?bytes=0"), headers=HEADERS)
                resp = conn.getresponse()
                resp.read()
                dt = (time.perf_counter() - t0) * 1000
                _check(resp)
                if i == 0:  # first request includes the connection set-up
                    ray = resp.getheader("cf-ray") or ""
                    self.result["server"] = ray.rsplit("-", 1)[-1] if "-" in ray else urlparse(BASE).hostname
                    continue
                samples.append(dt)
                self.progress = 0.1 * (i / count)
        finally:
            conn.close()
        self.result["ping"] = round(statistics.median(samples), 1)
        self.result["jitter"] = round(statistics.mean(abs(a - b) for a, b in zip(samples, samples[1:])), 1)

    def _transfer(self, worker, progress_from: float) -> float:
        counter = {"bytes": 0}
        lock = threading.Lock()
        stop = time.perf_counter() + DURATION
        errors = []

        def add(n):
            with lock:
                counter["bytes"] += n

        threads = [threading.Thread(target=self._safe(worker, errors), args=(stop, add), daemon=True)
                   for _ in range(STREAMS)]
        start = time.perf_counter()
        for t in threads:
            t.start()
        key = "down" if worker == self._download_worker else "up"
        # Ignore the first second (TCP ramp-up) when computing the final figure.
        warm_bytes, warm_time = None, None
        while any(t.is_alive() for t in threads):
            time.sleep(0.25)
            now = time.perf_counter()
            elapsed = now - start
            if warm_bytes is None and elapsed >= 1.0:
                warm_bytes, warm_time = counter["bytes"], now
            self.result[key] = round(counter["bytes"] * 8 / max(elapsed, 0.001) / 1e6, 1)
            self.progress = progress_from + 0.45 * min(1.0, elapsed / DURATION)
        end = time.perf_counter()
        if counter["bytes"] == 0:
            raise RuntimeError(errors[0] if errors else "no data transferred")
        if warm_bytes is not None and end - warm_time > 1:
            mbps = (counter["bytes"] - warm_bytes) * 8 / (end - warm_time) / 1e6
        else:
            mbps = counter["bytes"] * 8 / (end - start) / 1e6
        self.result[key] = round(mbps, 1)
        return self.result[key]

    @staticmethod
    def _safe(fn, errors):
        def run(*args):
            try:
                fn(*args)
            except Exception as exc:
                errors.append(exc)
        return run

    @staticmethod
    def _download_worker(stop: float, add):
        conn = _conn()
        try:
            while time.perf_counter() < stop:
                conn.request("GET", _path(f"/__down?bytes={DOWN_BYTES}"), headers=HEADERS)
                resp = conn.getresponse()
                _check(resp)
                while time.perf_counter() < stop:
                    chunk = resp.read(CHUNK)
                    if not chunk:
                        break
                    add(len(chunk))
                else:
                    break  # time is up mid-response: drop the connection
                resp.read()
        finally:
            conn.close()

    @staticmethod
    def _upload_worker(stop: float, add):
        conn = _conn()
        try:
            while time.perf_counter() < stop:
                conn.putrequest("POST", _path("/__up"), skip_accept_encoding=True)
                for k, v in {**HEADERS, "Content-Type": "application/octet-stream",
                             "Content-Length": str(UP_BYTES)}.items():
                    conn.putheader(k, v)
                conn.endheaders()
                sent = 0
                while sent < UP_BYTES:
                    if time.perf_counter() >= stop:
                        return  # time is up mid-upload: drop the connection
                    n = min(CHUNK, UP_BYTES - sent)
                    conn.send(UP_BLOCK[:n])
                    sent += n
                    add(n)
                resp = conn.getresponse()
                resp.read()
                _check(resp)
        finally:
            conn.close()


def _check(resp) -> None:
    if resp.status != 200:
        raise RuntimeError(f"שרת הבדיקה החזיר שגיאה {resp.status}" +
                           (" (יותר מדי בדיקות ברצף, נסה שוב בעוד כמה דקות)" if resp.status == 429 else ""))


def _friendly_error(exc: Exception) -> str:
    text = f"{type(exc).__name__}: {exc}"
    if isinstance(exc, (OSError, http.client.HTTPException)):
        return "אין חיבור לשרת הבדיקה. בדוק שיש אינטרנט. (" + text + ")"
    return text
