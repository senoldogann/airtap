"""Side effects of the action eval on the real Mac: the fixture web server, app setup and read-back.

Everything here touches only eval-owned things: a loopback server, new Safari/TextEdit documents
the eval opens and closes, and a sandbox folder under ``~/AirtapEval``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from pydantic import JsonValue

SANDBOX = Path.home() / "AirtapEval"
_OSASCRIPT_TIMEOUT_S = 15.0


class FixtureSetupError(RuntimeError):
    """The eval could not put the Mac into a task's starting state."""


class FixtureServer:
    """Serves the fixture page and keeps the latest state each task page posts."""

    def __init__(self, html_path: Path) -> None:
        self._html = html_path.read_bytes()
        self._states: dict[str, dict[str, JsonValue]] = {}
        self._lock = threading.Lock()
        server = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(server._html)

            def do_POST(self) -> None:
                task = parse_qs(urlparse(self.path).query).get("task", [""])[0]
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                parsed = json.loads(body or b"{}")
                if isinstance(parsed, dict):
                    with server._lock:
                        server._states[task] = parsed
                self.send_response(204)
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - BaseHTTPRequestHandler's signature
                return

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    @property
    def port(self) -> int:
        return self._httpd.server_address[1]

    def url(self, page: str) -> str:
        return f"http://127.0.0.1:{self.port}/?task={page}"

    def reset(self, page: str) -> None:
        with self._lock:
            self._states.pop(page, None)

    def state(self, page: str) -> dict[str, JsonValue]:
        with self._lock:
            return dict(self._states.get(page, {}))

    def wait_loaded(self, page: str, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.state(page).get("loaded") is True:
                return
            time.sleep(0.05)
        raise FixtureSetupError(f"fixture page {page!r} did not load within {timeout_s:.0f}s")

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


def osascript(script: str) -> str:
    proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=_OSASCRIPT_TIMEOUT_S, check=False)
    if proc.returncode != 0:
        raise FixtureSetupError(f"osascript failed ({proc.returncode}): {proc.stderr.strip()[:300]} | script={script[:200]!r}")
    return proc.stdout.strip()


def _as_applescript_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def open_safari_page(url: str) -> None:
    osascript(f'tell application "Safari"\nactivate\nmake new document with properties {{URL:{_as_applescript_string(url)}}}\nend tell')


def safari_url() -> str:
    """The URL of Safari's front document."""
    return osascript('tell application "Safari" to if (count of documents) > 0 then get URL of front document')


def wait_safari_url(fragment: str, timeout_s: float) -> str:
    """Safari's front URL once it contains ``fragment``, or the last URL seen when time runs out."""
    deadline = time.monotonic() + timeout_s
    url = safari_url()
    while fragment.lower() not in url.lower() and time.monotonic() < deadline:
        time.sleep(0.25)
        url = safari_url()
    return url


def wait_safari_loaded(url: str, timeout_s: float) -> None:
    """Wait until Safari's front document has left about:blank and has a title."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        state = osascript(
            'tell application "Safari" to if (count of documents) > 0 then get (URL of front document) & "\t" & (name of front document)'
        )
        current, _, title = state.partition("\t")
        if current.startswith("http") and title.strip() and title.strip() != current:
            return
        time.sleep(0.25)
    raise FixtureSetupError(f"Safari did not load {url} within {timeout_s:.0f} s")


def close_safari_window() -> None:
    """Close the eval's Safari window with every tab the agent opened in it."""
    osascript('tell application "Safari" to if (count of documents) > 0 then close front window')


def open_textedit(text: str) -> None:
    osascript(f'tell application "TextEdit"\nactivate\nmake new document with properties {{text:{_as_applescript_string(text)}}}\nend tell')


def textedit_text() -> str:
    return osascript('tell application "TextEdit" to get text of front document')


def close_textedit() -> None:
    osascript('tell application "TextEdit" to if (count of documents) > 0 then close front document saving no')


def open_finder_sandbox(relative: str) -> Path:
    folder = SANDBOX / relative
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    osascript(f'tell application "Finder"\nactivate\nopen (POSIX file {_as_applescript_string(str(folder))} as alias)\nend tell')
    return folder


def close_finder_window() -> None:
    osascript('tell application "Finder" to if (count of Finder windows) > 0 then close front Finder window')


def clear_clipboard() -> None:
    subprocess.run(["pbcopy"], input=b"", check=True, timeout=5)


def clipboard_text() -> str:
    return subprocess.run(["pbpaste"], capture_output=True, text=True, check=True, timeout=5).stdout


def front_app() -> str:
    return osascript('tell application "System Events" to get name of first application process whose frontmost is true')


def quit_app(name: str) -> None:
    osascript(f"tell application {_as_applescript_string(name)} to quit")
