"""Server log file: every `airtap.*` record, with its structured fields, in `~/.airtap/logs/server.log`.

The terminal only shows warnings and scrolls away; this file is what a later debugging session reads
to see what a phone command actually did (events, planner routes, reflex errors).
"""

from __future__ import annotations

import json
import logging
import os
from io import TextIOWrapper
from logging.handlers import RotatingFileHandler
from pathlib import Path

from airtap.redact import redact_secrets

# Attributes every LogRecord has; anything else came in through `extra=`.
_STANDARD_ATTRS: frozenset[str] = frozenset(logging.LogRecord("", 0, "", 0, "", None, None).__dict__) | {
    "message",
    "asctime",
}
_MAX_BYTES = 5_000_000
_BACKUPS = 3


class FieldsFormatter(logging.Formatter):
    """`time level logger message {extra fields as JSON}`, with every secret masked: events carry the pairing
    link (`hello`), typed text and shell output, and the file outlives the token."""

    def format(self, record: logging.LogRecord) -> str:
        base = super().format(record)
        fields = {k: v for k, v in record.__dict__.items() if k not in _STANDARD_ATTRS}
        line = f"{base} {json.dumps(fields, ensure_ascii=False, default=str)}" if fields else base
        return redact_secrets(line)


class PrivateRotatingFileHandler(RotatingFileHandler):
    """A rotating log readable by its owner only (0600), each new file included."""

    def _open(self) -> TextIOWrapper:
        stream = super()._open()
        os.chmod(self.baseFilename, 0o600)
        return stream


def attach_server_log(log_dir: Path) -> Path:
    """Route `airtap.*` INFO+ records into a rotating file under ``log_dir``; returns the file path."""
    log_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(log_dir, 0o700)
    path = log_dir / "server.log"
    for old in log_dir.glob("server.log*"):
        os.chmod(old, 0o600)
    handler = PrivateRotatingFileHandler(path, maxBytes=_MAX_BYTES, backupCount=_BACKUPS, encoding="utf-8")
    handler.setLevel(logging.INFO)
    handler.setFormatter(FieldsFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    # A handler on the logger disables logging's last-resort stderr output, so keep warnings on the terminal.
    terminal = logging.StreamHandler()
    terminal.setLevel(logging.WARNING)
    terminal.setFormatter(logging.Formatter("%(message)s"))
    root = logging.getLogger("airtap")
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    root.addHandler(terminal)
    return path
