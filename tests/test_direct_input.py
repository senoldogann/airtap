"""Direct control from the phone: event order, backlog merging, the daemon's new ops, the socket gate."""

from __future__ import annotations

import asyncio
import json
import platform
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from airtap.config import AirtapConfig
from airtap.os.native_bridge import NativeDaemonClient, has_native_binary
from airtap.server.app import AirtapRuntime, create_app
from airtap.server.direct_input import (
    DirectInput,
    DirectInputError,
    DirectKeys,
    DirectPointer,
    DirectScroll,
    DirectText,
    merge_backlog,
    scroll_pixels,
)


def _ptr(phase: str, x: float) -> DirectPointer:
    return DirectPointer.model_validate({"phase": phase, "x_norm": x, "y_norm": 0.5, "button": "left", "click_state": 1})


def test_backlog_keeps_press_and_release_and_only_the_last_drag_move() -> None:
    events = [_ptr("press", 0.1), _ptr("drag", 0.2), _ptr("drag", 0.3), _ptr("drag", 0.4), _ptr("release", 0.4)]
    merged = merge_backlog(list(events))
    assert [(e.phase, e.x_norm) for e in merged if isinstance(e, DirectPointer)] == [
        ("press", 0.1),
        ("drag", 0.4),
        ("release", 0.4),
    ]


def test_back_to_back_scrolls_add_up_within_one_view() -> None:
    a = DirectScroll(x_norm=0.5, y_norm=0.5, dx_norm=0.0, dy_norm=0.7)
    b = DirectScroll(x_norm=0.6, y_norm=0.4, dx_norm=0.1, dy_norm=0.6)
    (only,) = merge_backlog([a, b])
    assert isinstance(only, DirectScroll)
    assert (only.x_norm, only.dx_norm, only.dy_norm) == (0.6, 0.1, 1.0)
    assert scroll_pixels(only, (1710, 1112)) == (171, 1112)


def test_typed_text_joins_but_never_crosses_a_key_or_a_click() -> None:
    events = [DirectText(text="He"), DirectText(text="y"), DirectKeys(keys=["delete"]), DirectText(text="!"), _ptr("press", 0.1)]
    merged = merge_backlog(list(events))
    assert [e.model_dump() for e in merged[:3]] == [{"text": "Hey"}, {"keys": ["delete"]}, {"text": "!"}]
    assert isinstance(merged[3], DirectPointer)


@pytest.mark.skipif(platform.system() != "Darwin" or not has_native_binary(), reason="needs the macOS airtap-mac daemon")
def test_daemon_knows_the_direct_ops_and_rejects_missing_fields() -> None:
    """Malformed requests only: the daemon must answer without posting any event to the real screen."""

    async def run() -> list[dict[str, object]]:
        client = NativeDaemonClient()
        try:
            return [
                await client.call("mouse_press", timeout_s=2.0, x=1.0, y=1.0),
                await client.call("mouse_release", timeout_s=2.0, button="left"),
                await client.call("mouse_drag_to", timeout_s=2.0, x=1.0),
                await client.call("scroll_px", timeout_s=2.0, x=1.0, y=1.0),
            ]
        finally:
            await client.close()

    replies = asyncio.run(run())
    assert [r.get("ok") for r in replies] == [False, False, False, False]
    assert all(str(r.get("reason", "")).startswith("need ") for r in replies), replies


def test_dry_run_server_refuses_direct_input_with_a_reason(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    app = create_app(AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8765"))
    with TestClient(app) as client, client.websocket_connect(f"/ws/control?token={cfg.pair_token}") as ws:
        assert json.loads(ws.receive_text())["type"] == "hello"
        _ = ws.receive_text()  # clients_changed
        press = {"phase": "press", "x_norm": 0.5, "y_norm": 0.5, "button": "left", "click_state": 1}
        ws.send_text(json.dumps({"type": "pointer_direct", "payload": press}))
        reply = json.loads(ws.receive_text())
        assert reply["type"] == "assistant_say"
        assert "Doğrudan kontrol" in reply["payload"]["text"]
        # An out-of-range point is dropped, not clamped onto the screen edge.
        ws.send_text(json.dumps({"type": "pointer_direct", "payload": {**press, "x_norm": 1.4}}))
        ws.send_text(json.dumps({"type": "ping", "payload": {}}))
        assert json.loads(ws.receive_text())["type"] == "pong"


def test_hover_moves_collapse_to_the_last_one_but_never_merge_into_a_drag() -> None:
    def ev(phase: str, x: float) -> DirectPointer:
        return DirectPointer.model_validate({"phase": phase, "x_norm": x, "y_norm": 0.5, "button": "left", "click_state": 1})

    merged = merge_backlog([ev("move", 0.1), ev("move", 0.2), ev("press", 0.2), ev("drag", 0.3), ev("move", 0.4)])
    assert [(e.phase, e.x_norm) for e in merged if isinstance(e, DirectPointer)] == [
        ("move", 0.2),
        ("press", 0.2),
        ("drag", 0.3),
        ("move", 0.4),
    ]


@pytest.mark.skipif(platform.system() != "Darwin" or not has_native_binary(), reason="needs the macOS airtap-mac daemon")
def test_trackpad_start_reads_the_real_pointer_inside_the_view() -> None:
    """Read-only: the pointer is asked for, never moved."""

    async def run() -> tuple[float, float]:
        client = NativeDaemonClient()

        async def no_error(exc: DirectInputError) -> None:
            raise exc

        try:
            return await DirectInput(client, lambda: (1710, 1112), no_error).pointer_norm()
        finally:
            await client.close()

    x, y = asyncio.run(run())
    assert 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0


def test_keys_take_all_four_sticky_modifiers_and_a_key() -> None:
    assert DirectKeys(keys=["ctrl", "alt", "shift", "cmd", "t"]).keys[-1] == "t"
    with pytest.raises(ValidationError):
        DirectKeys(keys=["ctrl", "alt", "shift", "cmd", "fn", "t"])


def test_every_press_and_release_reaches_the_server_log_in_screen_points(caplog: pytest.LogCaptureFixture) -> None:
    class AcceptingDaemon(NativeDaemonClient):
        async def mouse_press(self, x: float, y: float, button: str, click_state: int) -> dict[str, object]:
            return {"ok": True}

        async def mouse_release(self, x: float, y: float, button: str, click_state: int) -> dict[str, object]:
            return {"ok": True}

    async def no_error(exc: DirectInputError) -> None:
        raise exc

    async def run() -> None:
        direct = DirectInput(AcceptingDaemon(), lambda: (1710, 1112), no_error)
        for phase in ("press", "release"):
            ev = DirectPointer.model_validate({"phase": phase, "x_norm": 0.01, "y_norm": 0.01, "button": "left", "click_state": 1})
            direct.submit(ev)
        for _ in range(100):
            if len([r for r in caplog.records if r.getMessage() == "direct button"]) == 2:
                break
            await asyncio.sleep(0.01)
        await direct.close()

    caplog.set_level("INFO", logger="airtap.server")
    asyncio.run(run())
    logged = [
        (r.__dict__["phase"], r.__dict__["x"], r.__dict__["y"], r.__dict__["ok"])
        for r in caplog.records
        if r.getMessage() == "direct button"
    ]
    assert logged == [("press", 17, 11, True), ("release", 17, 11, True)]  # the top-left of the menu bar
