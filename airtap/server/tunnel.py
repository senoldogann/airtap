"""QR code rendering (terminal + SVG) and resilient cloudflared HTTPS Quick Tunnel."""

from __future__ import annotations

import io
import logging
import os
import re
import shutil
import subprocess
import threading

import segno

logger = logging.getLogger("airtap.tunnel")

_TRYCF_RE = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
_QR_CACHE: dict[str, str] = {}


def make_qr_svg(url: str) -> str:
    cached = _QR_CACHE.get(url)
    if cached is not None:
        return cached
    qr = segno.make(url, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=5, border=2, dark="#111113", light="#ffffff", xmldecl=False)
    svg = buf.getvalue().decode("utf-8")
    if len(_QR_CACHE) > 8:
        _QR_CACHE.clear()
    _QR_CACHE[url] = svg
    return svg


def render_terminal_qr(url: str) -> str:
    qr = segno.make(url, error="m")
    buf = io.StringIO()
    qr.terminal(out=buf, compact=True, border=1)
    return buf.getvalue()


class QuickTunnel:
    """Starts a zero-config cloudflared HTTPS quick tunnel and continuously drains pipes."""

    def __init__(self, port: int):
        self.port = port
        self.proc: subprocess.Popen[str] | None = None
        self.public_url: str | None = None
        self._url_ready = threading.Event()
        self._edge_ready = threading.Event()

    @property
    def is_alive(self) -> bool:
        return bool(self.proc is not None and self.proc.poll() is None)

    def _drain_stream(self, stream: io.TextIOBase | None, scan_url: bool) -> None:
        if stream is None:
            return
        try:
            for line in stream:
                if scan_url:
                    if not self._url_ready.is_set():
                        m = _TRYCF_RE.search(line)
                        if m:
                            self.public_url = m.group(0)
                            self._url_ready.set()
                    if not self._edge_ready.is_set() and "Registered tunnel connection" in line:
                        self._edge_ready.set()
                    if (
                        (" ERR " in line or " WRN " in line or "failed" in line.lower())
                        and "Configuration file /dev/null was empty" not in line
                        and "Cannot determine default origin certificate path" not in line
                    ):
                        logger.warning("cloudflared: %s", line.strip()[:220])
        except Exception as exc:
            logger.debug("Tunnel stream reader closed: %s", exc)

    def start(self, timeout_s: float = 12.0) -> str | None:
        if not shutil.which("cloudflared"):
            return None
        self._url_ready.clear()
        self._edge_ready.clear()
        self.public_url = None
        try:
            self.proc = subprocess.Popen(
                [
                    "cloudflared",
                    "tunnel",
                    "--config",
                    os.devnull,
                    "--protocol",
                    "http2",
                    "--url",
                    f"http://127.0.0.1:{self.port}",
                    "--no-autoupdate",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        except OSError as exc:
            logger.warning("Failed to launch cloudflared: %s", exc)
            self.proc = None
            return None

        threading.Thread(target=self._drain_stream, args=(self.proc.stderr, True), daemon=True).start()
        threading.Thread(target=self._drain_stream, args=(self.proc.stdout, False), daemon=True).start()

        if not self._url_ready.wait(timeout=timeout_s) or not self.public_url:
            logger.warning("cloudflared quick tunnel timed out after %.1fs; cleaning up", timeout_s)
            self.stop()
            return None
        # Wait briefly for Cloudflare edge registration so the QR URL is live immediately
        self._edge_ready.wait(timeout=4.0)
        return self.public_url

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
