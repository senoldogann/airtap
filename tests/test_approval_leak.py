"""A STOP while an approval request is being sent must not leave the approval pending: a pending
approval also turns voice "dur" / "iptal" off until the server restarts. Audit finding, 2026-12-17."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, cast

from fastapi import WebSocket

from airtap.config import AirtapConfig
from airtap.models import ApprovalRequest
from airtap.server.app import AirtapRuntime


async def test_stop_during_the_approval_broadcast_leaves_nothing_pending(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    runtime = AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8942")
    runtime.control_clients.add(cast(WebSocket, object()))
    sending = asyncio.Event()

    async def slow_broadcast(event_type: str, payload: dict[str, Any]) -> None:
        sending.set()
        await asyncio.Event().wait()  # a phone on a slow link: the send never finishes

    runtime.broadcast = slow_broadcast  # type: ignore[method-assign]  # hold the request in its broadcast
    req = ApprovalRequest(plan_id="p", step_id="s", title="Delete", detail="risky", op="click_ax")
    task = asyncio.create_task(runtime.request_approval(req))
    await sending.wait()
    task.cancel()  # what trigger_stop does to the run
    await asyncio.gather(task, return_exceptions=True)
    assert runtime._pending_approvals == {}
    assert runtime._pending_approval_reqs == {}


async def test_voice_stop_denies_a_waiting_approval(tmp_path: Path) -> None:
    """ "Dur" while the approval sheet is up is exactly when STOP matters: the approval is denied at once."""
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    runtime = AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8942")
    said: list[str] = []

    async def record(event_type: str, payload: dict[str, Any]) -> None:
        said.append(str(payload.get("text", "")))

    runtime.broadcast = record  # type: ignore[method-assign]  # no phones in this test
    waiting: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
    runtime._pending_approvals["apr"] = waiting
    await runtime.handle_heard_text("dur", cast(WebSocket, object()))
    assert waiting.done() and waiting.result() is False
    assert said == ["Durduruldu."]
