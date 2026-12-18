"""Python bridge to the compiled Apple Silicon Swift daemon (`airtap/bin/airtap-mac`).

Provides:
- Persistent JSON-RPC `NativeDaemonClient` (`airtap-mac serve`) eliminating process-spawn latency
- GPU ScreenCaptureKit live stream with cursor (`NativeScreenStream`)
- System-wide global double-Esc kill switch with auto-restart (`GlobalEscWatcher`)
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import platform
import struct
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import Any

from airtap.models import AXNode
from airtap.os.fingerprint import make_ax_fingerprint

logger = logging.getLogger("airtap.native")

NATIVE_BIN = Path(__file__).resolve().parent.parent / "bin" / "airtap-mac"


def has_native_binary() -> bool:
    return platform.system() == "Darwin" and NATIVE_BIN.is_file()


def run_native_info() -> dict[str, Any] | None:
    if not has_native_binary():
        return None
    try:
        out = subprocess.check_output([str(NATIVE_BIN), "info"], text=True, timeout=2.0).strip()
        return json.loads(out)
    except Exception as exc:
        logger.warning("Failed to query airtap-mac info: %s", exc)
        return None


def _ocr_dicts_to_nodes(raw_elements: list[dict[str, Any]], screen_w: int, screen_h: int) -> list[AXNode]:
    nodes: list[AXNode] = []
    for raw in raw_elements[:30]:
        title = str(raw.get("title", "")).strip()
        if not title:
            continue
        x, y, w, h = int(raw["x"]), int(raw["y"]), int(raw["w"]), int(raw["h"])
        nodes.append(
            AXNode(
                id=str(raw["id"]),
                role="OCRText",
                title=title,
                x=x,
                y=y,
                w=w,
                h=h,
                fingerprint=make_ax_fingerprint("OCRText", title, x, y, screen_w, screen_h),
                source="ocr",
            )
        )
    return nodes


def run_neural_ocr_sync(screen_w: int, screen_h: int, level: str = "fast") -> list[AXNode]:
    """One-shot fallback OCR if daemon is unavailable."""
    if not has_native_binary():
        return []
    try:
        cmd = [str(NATIVE_BIN), "ocr"]
        if level == "accurate":
            cmd.append("--accurate")
        out = subprocess.check_output(cmd, text=True, timeout=2.5).strip()
        data = json.loads(out)
        if not data.get("ok"):
            logger.debug("Native OCR returned not ok: %s", data.get("error"))
            return []
        return _ocr_dicts_to_nodes(data.get("elements", []), screen_w, screen_h)
    except Exception as exc:
        logger.warning("Native Neural OCR failed: %s", exc)
        return []


_IDEMPOTENT_OPS = frozenset(
    {
        "ping",
        "front_app",
        "ax_tree",
        "hit_test",
        "list_apps",
        "screenshot",
        "ocr",
        "focus_app",
        "launch_app",
        "pointer_get",
        "pointer_move",
        # A second button-up does nothing, and a lost one leaves the Mac's button held.
        "mouse_release",
    }
)


class _RequestNotDelivered(ConnectionError):
    """The request could not be written to the daemon, so it certainly did not run."""


OUTCOME_UNKNOWN = "outcome_unknown"
"""Key set (True) on the reply of an input op that reached the daemon but got no answer: it may have run."""


def outcome_unknown(res: dict[str, Any]) -> bool:
    """Whether an input op may have run although it reports failure (so it must not be repeated another way)."""
    return res.get(OUTCOME_UNKNOWN) is True


class NativeDaemonClient:
    """Persistent newline-delimited JSON-RPC client for `airtap-mac serve`."""

    def __init__(self) -> None:
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._stderr_task: asyncio.Task[None] | None = None
        self._req_id = 0
        self._closed = False

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        try:
            while True:
                line = await proc.stderr.readline()
                if not line:
                    break
                msg = line.decode("utf-8", errors="ignore").strip()
                if msg:
                    logger.debug("[airtap-mac stderr] %s", msg)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.debug("Daemon stderr drain ended: %s", exc)

    async def _ensure_started(self) -> asyncio.subprocess.Process:
        if self._closed:
            raise RuntimeError("NativeDaemonClient is closed")
        if self._proc is not None and self._proc.returncode is None:
            return self._proc
        if not has_native_binary():
            raise FileNotFoundError(f"Native binary missing at {NATIVE_BIN}")

        proc = await asyncio.create_subprocess_exec(
            str(NATIVE_BIN),
            "serve",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=4 << 20,
        )
        self._proc = proc
        if self._stderr_task:
            self._stderr_task.cancel()
        self._stderr_task = asyncio.create_task(self._drain_stderr(proc))
        return proc

    async def _send_rpc(self, op: str, timeout_s: float = 2.5, **kwargs: Any) -> dict[str, Any]:
        proc = await self._ensure_started()
        if proc.stdin is None or proc.stdout is None:
            raise RuntimeError("Daemon pipes unavailable")
        self._req_id += 1
        req_id = self._req_id
        payload = {"id": req_id, "op": op, **kwargs}
        line = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            proc.stdin.write(line)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise _RequestNotDelivered(str(exc)) from exc

        deadline = asyncio.get_running_loop().time() + timeout_s
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError(f"airtap-mac '{op}' (id={req_id}) timed out after {timeout_s}s")
            raw = await asyncio.wait_for(proc.stdout.readline(), timeout=remaining)
            if not raw:
                raise EOFError("airtap-mac serve closed stdout unexpectedly")
            parsed = json.loads(raw.decode("utf-8", errors="ignore"))
            resp_id = parsed.get("id")
            # A reply to an earlier request whose reader was cancelled (STOP) — discard it.
            if isinstance(resp_id, int) and resp_id < req_id:
                logger.warning("Discarding stale daemon reply", extra={"stale_id": resp_id, "expected_id": req_id})
                continue
            if resp_id not in (None, req_id):
                raise ConnectionResetError(f"Mismatched RPC id: expected {req_id}, got {resp_id}")
            return parsed

    async def call(self, op: str, *, timeout_s: float = 2.5, **kwargs: Any) -> dict[str, Any]:
        """One RPC. Read-only ops retry once after a daemon restart; input-injecting ops
        (clicks, typing, drawing) are retried only if the request never reached the daemon,
        so a slow reply can never make the Mac click or type twice."""
        async with self._lock:
            for attempt in range(2):
                try:
                    return await self._send_rpc(op, timeout_s=timeout_s, **kwargs)
                except _RequestNotDelivered as exc:
                    logger.warning("Native daemon RPC '%s' not delivered (attempt %d): %s", op, attempt + 1, exc)
                    await self._kill_proc()
                    if attempt == 1:
                        return {"ok": False, "error": str(exc)}
                except (TimeoutError, EOFError, BrokenPipeError, ConnectionResetError) as exc:
                    logger.warning("Native daemon RPC '%s' failed (attempt %d): %s", op, attempt + 1, exc)
                    await self._kill_proc()
                    if op not in _IDEMPOTENT_OPS:
                        return {"ok": False, "error": str(exc), OUTCOME_UNKNOWN: True}
                    if attempt == 1:
                        return {"ok": False, "error": str(exc)}
        return {"ok": False, "error": "unreachable"}

    async def ping(self) -> dict[str, Any]:
        return await self.call("ping", timeout_s=1.0)

    async def front_app(self) -> dict[str, Any]:
        return await self.call("front_app", timeout_s=0.8)

    async def ax_tree(self, max_nodes: int = 40) -> dict[str, Any]:
        return await self.call("ax_tree", timeout_s=1.5, max_nodes=max_nodes)

    async def hit_test(self, x: int, y: int) -> dict[str, Any]:
        return await self.call("hit_test", timeout_s=0.8, x=int(x), y=int(y))

    async def press_at(self, x: int, y: int, expected_title: str = "", expected_role: str = "") -> dict[str, Any]:
        return await self.call(
            "press_at",
            timeout_s=1.0,
            x=int(x),
            y=int(y),
            expected_title=expected_title,
            expected_role=expected_role,
        )

    async def type_fast(self, text: str, enter: bool = False) -> dict[str, Any]:
        return await self.call("type_fast", timeout_s=4.0, text=text, enter=enter)

    async def hotkey(self, keys: list[str]) -> dict[str, Any]:
        return await self.call("hotkey", timeout_s=1.0, keys=keys)

    async def focus_app(self, app: str) -> dict[str, Any]:
        return await self.call("focus_app", timeout_s=4.0, app=app)

    async def launch_app(self, app: str) -> dict[str, Any]:
        return await self.call("launch_app", timeout_s=4.0, app=app)

    async def list_apps(self) -> dict[str, Any]:
        return await self.call("list_apps", timeout_s=2.0)

    async def mouse_click(
        self,
        x: float,
        y: float,
        *,
        button: str = "left",
        clicks: int = 1,
        modifiers: list[str] | None = None,
    ) -> dict[str, Any]:
        return await self.call(
            "mouse_click",
            timeout_s=1.5,
            x=float(x),
            y=float(y),
            button=button,
            clicks=int(clicks),
            modifiers=modifiers or [],
        )

    async def drag(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        *,
        duration_ms: int = 180,
        button: str = "left",
    ) -> dict[str, Any]:
        return await self.call(
            "drag",
            timeout_s=max(2.0, duration_ms / 1000.0 + 1.5),
            x1=float(x1),
            y1=float(y1),
            x2=float(x2),
            y2=float(y2),
            duration_ms=int(duration_ms),
            button=button,
        )

    async def draw_path(
        self,
        points: list[list[float]],
        *,
        duration_ms: int = 260,
        button: str = "left",
    ) -> dict[str, Any]:
        return await self.call(
            "draw_path",
            timeout_s=max(2.5, duration_ms / 1000.0 + 2.0),
            points=points,
            duration_ms=int(duration_ms),
            button=button,
        )

    async def mouse_press(self, x: float, y: float, button: str, click_state: int) -> dict[str, Any]:
        """Hold a button down at a point (direct control; the release comes as its own call)."""
        return await self.call("mouse_press", timeout_s=0.5, x=float(x), y=float(y), button=button, click_state=int(click_state))

    async def mouse_release(self, x: float, y: float, button: str, click_state: int) -> dict[str, Any]:
        return await self.call("mouse_release", timeout_s=0.5, x=float(x), y=float(y), button=button, click_state=int(click_state))

    async def mouse_drag_to(self, x: float, y: float, button: str) -> dict[str, Any]:
        """Move the pointer with the button held, as a finger dragging does."""
        return await self.call("mouse_drag_to", timeout_s=0.5, x=float(x), y=float(y), button=button)

    async def scroll_px(self, x: float, y: float, dx: int, dy: int) -> dict[str, Any]:
        """Scroll by pixels at a point (positive dy shows what is above, as a finger moving down)."""
        return await self.call("scroll_px", timeout_s=0.5, x=float(x), y=float(y), dx=int(dx), dy=int(dy))

    async def pointer_get(self) -> dict[str, Any]:
        """Current real pointer position in global screen points: {ok, x, y}."""
        return await self.call("pointer_get", timeout_s=0.5)

    async def pointer_move(self, x: float, y: float) -> dict[str, Any]:
        """Move the real pointer with a mouseMoved event (no click, no input suppression)."""
        return await self.call("pointer_move", timeout_s=0.5, x=float(x), y=float(y))

    async def screenshot(self, max_width: int = 1152, quality: int = 68) -> dict[str, Any]:
        return await self.call("screenshot", timeout_s=2.5, max_width=int(max_width), quality=int(quality))

    async def open_url(self, url: str) -> dict[str, Any]:
        # A browser that is not running starts cold: Chrome took over 2 s, the RPC timed out, the daemon was
        # restarted and the step failed as drift (live use, 2026-12-17). The daemon itself waits up to 3 s.
        return await self.call("open_url", timeout_s=5.0, url=url)

    async def ocr(self, level: str = "fast") -> dict[str, Any]:
        return await self.call("ocr", timeout_s=3.0, level=level)

    async def _kill_proc(self) -> None:
        if self._stderr_task:
            self._stderr_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._stderr_task
            self._stderr_task = None
        if self._proc is not None:
            if self._proc.returncode is None:
                self._proc.terminate()
                try:
                    await asyncio.wait_for(self._proc.wait(), timeout=1.5)
                except TimeoutError:
                    self._proc.kill()
                    with contextlib.suppress(Exception):
                        await self._proc.wait()
            self._proc = None

    async def close(self) -> None:
        self._closed = True
        await self._kill_proc()


class NativeScreenStream:
    """Async reader yielding GPU-encoded ScreenCaptureKit JPEG frames with live cursor."""

    def __init__(self, fps: int = 12, max_width: int = 1280, quality: int = 65):
        self.fps = fps
        self.max_width = max_width
        self.quality = quality
        self._proc: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task[None] | None = None

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        try:
            while True:
                line = await proc.stderr.readline()
                if not line:
                    break
                msg = line.decode("utf-8", errors="ignore").strip()
                if msg:
                    logger.warning("[airtap-mac stream] %s", msg)
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def start(self) -> None:
        if not has_native_binary():
            raise FileNotFoundError(f"Native binary missing at {NATIVE_BIN}")
        self._proc = await asyncio.create_subprocess_exec(
            str(NATIVE_BIN),
            "stream",
            str(self.fps),
            str(self.max_width),
            str(self.quality),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=4 << 20,
        )
        self._stderr_task = asyncio.create_task(self._drain_stderr(self._proc))

    async def read_frame(self) -> bytes | None:
        if self._proc is None or self._proc.stdout is None:
            return None
        try:
            hdr = await self._proc.stdout.readexactly(4)
            (length,) = struct.unpack(">I", hdr)
            if length <= 0 or length > 8 * 1024 * 1024:
                logger.warning("Native stream invalid frame length: %d", length)
                return None
            return await self._proc.stdout.readexactly(length)
        except asyncio.IncompleteReadError:
            return None

    async def stop(self) -> None:
        if self._stderr_task:
            self._stderr_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._stderr_task
            self._stderr_task = None
        if self._proc and self._proc.returncode is None:
            self._proc.terminate()
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=2.0)
            except TimeoutError:
                self._proc.kill()
                with contextlib.suppress(Exception):
                    await self._proc.wait()
        self._proc = None


class H264PacketKind(IntEnum):
    """The kind byte that starts every packet of `airtap-mac stream-h264` (decision 0002)."""

    DELTA = 0
    KEY = 1
    CACHE_JPEG = 2


@dataclass(frozen=True)
class H264Packet:
    """One packet of the H.264 stream: an Annex B access unit, or a JPEG for the server's frame cache."""

    kind: H264PacketKind
    payload: bytes


def parse_h264_packet(body: bytes) -> H264Packet:
    """Split a packet body (everything after its length prefix) into its kind and payload."""
    if not body:
        raise ValueError("empty H.264 stream packet")
    return H264Packet(kind=H264PacketKind(body[0]), payload=body[1:])


class NativeH264Stream:
    """One `airtap-mac stream-h264` process: a low-latency H.264 screen stream for a single client.

    The first access unit is a keyframe; the stream never needs another one, because a client that falls
    behind is disconnected and gets a new process.
    """

    def __init__(self, fps: int, max_width: int, bitrate: int) -> None:
        self.fps = fps
        self.max_width = max_width
        self.bitrate = bitrate
        self._proc: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task[None] | None = None

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        while True:
            line = await proc.stderr.readline()
            if not line:
                return
            msg = line.decode("utf-8", errors="replace").strip()
            if msg:
                logger.warning("airtap-mac stream-h264 stderr", extra={"line": msg})

    async def start(self) -> None:
        if not has_native_binary():
            raise FileNotFoundError(f"Native binary missing at {NATIVE_BIN}")
        self._proc = await asyncio.create_subprocess_exec(
            str(NATIVE_BIN),
            "stream-h264",
            str(self.fps),
            str(self.max_width),
            str(self.bitrate),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=8 << 20,
        )
        self._stderr_task = asyncio.create_task(self._drain_stderr(self._proc))

    async def read_packet(self) -> H264Packet | None:
        """The next packet, or None when the process ended."""
        if self._proc is None or self._proc.stdout is None:
            raise RuntimeError("NativeH264Stream.read_packet before start")
        try:
            hdr = await self._proc.stdout.readexactly(4)
        except asyncio.IncompleteReadError:
            return None
        (length,) = struct.unpack(">I", hdr)
        if length < 1 or length > 16 * 1024 * 1024:
            raise ValueError(f"stream-h264 packet length out of range: {length}")
        try:
            body = await self._proc.stdout.readexactly(length)
        except asyncio.IncompleteReadError:
            return None
        return parse_h264_packet(body)

    async def stop(self) -> None:
        if self._stderr_task:
            self._stderr_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._stderr_task
            self._stderr_task = None
        if self._proc and self._proc.returncode is None:
            self._proc.terminate()
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=2.0)
            except TimeoutError:
                self._proc.kill()
                await self._proc.wait()
        self._proc = None


ESC_RESTART_MAX_S = 60.0


def esc_restart_delay(failures: int) -> float:
    """Seconds before restarting the double-Esc watcher after ``failures`` exits in a row; pure (2, 4, 8 … 60)."""
    return min(ESC_RESTART_MAX_S, 2.0 * 2 ** max(0, failures - 1))


class GlobalEscWatcher:
    """Listens to system-wide CGEventTap double-Esc events; restarts for as long as the server runs and reports
    every change of its armed state, so the phone never shows a kill switch that is gone."""

    def __init__(self, on_kill: Callable[[], None], on_armed: Callable[[bool], None]):
        self.on_kill = on_kill
        self.on_armed = on_armed
        self._armed: bool = False
        self._proc: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task[None] | None = None
        self._stopped = False

    async def start(self) -> None:
        if not has_native_binary():
            return
        self._stopped = False
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._supervised_loop())

    @property
    def armed(self) -> bool:
        return self._armed

    def _set_armed(self, armed: bool) -> None:
        if armed != self._armed:
            self._armed = armed
            self.on_armed(armed)

    async def _supervised_loop(self) -> None:
        failures = 0
        while not self._stopped:
            started = time.monotonic()
            try:
                self._proc = await asyncio.create_subprocess_exec(
                    str(NATIVE_BIN),
                    "watch-esc",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                assert self._proc.stdout is not None
                while not self._stopped:
                    line = await self._proc.stdout.readline()
                    if not line:
                        break
                    try:
                        ev = json.loads(line.decode("utf-8", errors="ignore"))
                    except Exception:
                        continue
                    etype = ev.get("event")
                    if etype == "ready" or etype == "tap_reenabled":
                        self._set_armed(True)
                    elif etype == "error":
                        self._set_armed(False)
                        logger.error("Global double-Esc watcher error: %s", ev.get("reason"))
                    elif etype == "global_kill":
                        logger.warning("Global double-Esc kill switch triggered!")
                        self.on_kill()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("GlobalEscWatcher crashed: %s", exc)
            finally:
                self._set_armed(False)
                if self._proc and self._proc.returncode is None:
                    self._proc.terminate()
                self._proc = None

            if self._stopped:
                return
            # A watcher that ran a good while had a passing hiccup: start the backoff over.
            failures = 1 if time.monotonic() - started > ESC_RESTART_MAX_S else failures + 1
            delay = esc_restart_delay(failures)
            logger.warning("double-Esc watcher exited; restarting", extra={"failures": failures, "delay_s": delay})
            await asyncio.sleep(delay)

    async def stop(self) -> None:
        self._stopped = True
        self._armed = False
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        if self._proc and self._proc.returncode is None:
            self._proc.terminate()
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=1.5)
            except TimeoutError:
                self._proc.kill()
        self._proc = None
