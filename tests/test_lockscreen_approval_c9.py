"""Tests for PLAN.md Step C.9: Lock-screen approval with step screenshot and REST endpoint."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient

from airtap.config import AirtapConfig
from airtap.models import ApprovalRequest, AXNode, DesktopSnapshot, MacroPlan, MacroStep
from airtap.os.executor import SpeculativeExecutor, approval_screenshot_for_snapshot
from airtap.os.native_bridge import NativeDaemonClient
from airtap.os.perception import AXInspector
from airtap.server.app import AirtapRuntime, create_app


def _make_snapshot(frame_b64: str | None, frame_mime: str, elements: list[AXNode]) -> DesktopSnapshot:
    return DesktopSnapshot(
        front_app="Safari",
        bundle_id="com.apple.Safari",
        window_title="Test",
        elements=elements,
        frame_webp_b64=frame_b64,
        frame_mime=frame_mime,
    )


def test_approval_screenshot_for_snapshot_attaches_frame_normally() -> None:
    snap = _make_snapshot(
        "ZmFrZS1qcGVnLWJ5dGVz",
        "image/jpeg",
        [AXNode(id="e1", role="AXButton", title="Delete", x=10, y=10, w=80, h=30)],
    )
    b64, mime = approval_screenshot_for_snapshot(snap)
    assert b64 == "ZmFrZS1qcGVnLWJ5dGVz"
    assert mime == "image/jpeg"


def test_approval_screenshot_for_snapshot_omits_when_secure_field_present() -> None:
    snap = _make_snapshot(
        "c2VjcmV0LWZyYW1l",
        "image/webp",
        [
            AXNode(id="e1", role="AXButton", title="Sign In", x=10, y=10, w=80, h=30),
            AXNode(id="e2", role="AXSecureTextField", title="Password", x=10, y=50, w=180, h=28),
        ],
    )
    b64, mime = approval_screenshot_for_snapshot(snap)
    assert b64 is None
    assert mime == "image/jpeg"


def test_approval_screenshot_for_snapshot_omits_when_frame_absent() -> None:
    snap = _make_snapshot(
        None,
        "image/webp",
        [AXNode(id="e1", role="AXButton", title="OK", x=10, y=10, w=80, h=30)],
    )
    b64, mime = approval_screenshot_for_snapshot(snap)
    assert b64 is None
    assert mime == "image/jpeg"


def test_approval_request_serialization_with_and_without_screenshot() -> None:
    without_shot = ApprovalRequest(
        plan_id="pln_1",
        step_id="s_1",
        title="Delete file",
        detail="Risky shell command",
        op="shell",
    )
    dumped_without = without_shot.model_dump()
    assert dumped_without["screenshot_b64"] is None
    assert dumped_without["screenshot_mime"] == "image/jpeg"
    restored_without = ApprovalRequest.model_validate(dumped_without)
    assert restored_without.screenshot_b64 is None
    assert restored_without.screenshot_mime == "image/jpeg"

    with_shot = ApprovalRequest(
        plan_id="pln_2",
        step_id="s_2",
        title="Send email",
        detail="Risky click",
        op="click_ax",
        screenshot_b64="aW1hZ2UtZGF0YQ==",
        screenshot_mime="image/webp",
    )
    dumped_with = with_shot.model_dump()
    assert dumped_with["screenshot_b64"] == "aW1hZ2UtZGF0YQ=="
    assert dumped_with["screenshot_mime"] == "image/webp"
    restored_with = ApprovalRequest.model_validate_json(with_shot.model_dump_json())
    assert restored_with.screenshot_b64 == "aW1hZ2UtZGF0YQ=="
    assert restored_with.screenshot_mime == "image/webp"


class _StubDaemon:
    def __init__(self, response: dict[str, str | bool] | None, error: Exception | None) -> None:
        self._response = response
        self._error = error
        self.screenshot_calls: list[tuple[int, int]] = []

    async def front_app(self) -> dict[str, str | bool]:
        return {"ok": True, "front_app": "Terminal", "bundle_id": "com.apple.Terminal"}

    async def screenshot(self, max_width: int, quality: int) -> dict[str, str | bool]:
        self.screenshot_calls.append((max_width, quality))
        if self._error is not None:
            raise self._error
        return self._response or {}


@pytest.mark.asyncio
async def test_executor_captures_daemon_screenshot_when_snapshot_has_no_frame() -> None:
    daemon = _StubDaemon({"ok": True, "b64": "ZGFlbW9uLXNob3Q=", "mime": "image/jpeg"}, None)
    executor = SpeculativeExecutor(
        AXInspector(demo_mode=False),
        dry_run=False,
        yolo_mode=False,
        daemon=cast(NativeDaemonClient, daemon),
    )
    snap = _make_snapshot(None, "image/webp", [AXNode(id="e1", role="AXButton", title="Run", x=0, y=0, w=50, h=20)])
    plan = MacroPlan(goal="run rm", steps=[MacroStep(op="shell", command="rm -rf /tmp/airtap_test_c9", risk=2)])
    captured: list[ApprovalRequest] = []

    async def deny_and_capture(req: ApprovalRequest) -> bool:
        captured.append(req)
        return False

    res = await executor.execute_plan(plan, snap, abort_event=asyncio.Event(), on_approval=deny_and_capture)
    assert res.denied_by_user is True
    assert daemon.screenshot_calls == [(640, 55)]
    assert len(captured) == 1
    assert captured[0].screenshot_b64 == "ZGFlbW9uLXNob3Q="
    assert captured[0].screenshot_mime == "image/jpeg"


@pytest.mark.asyncio
async def test_executor_never_captures_screenshot_when_secure_field_present() -> None:
    daemon = _StubDaemon({"ok": True, "b64": "c2hvdWxkLW5vdC1sZWFr", "mime": "image/jpeg"}, None)
    executor = SpeculativeExecutor(
        AXInspector(demo_mode=False),
        dry_run=False,
        yolo_mode=False,
        daemon=cast(NativeDaemonClient, daemon),
    )
    snap = _make_snapshot(
        None,
        "image/webp",
        [AXNode(id="e1", role="AXSecureTextField", title="Password", x=0, y=0, w=120, h=24)],
    )
    plan = MacroPlan(goal="run rm", steps=[MacroStep(op="shell", command="rm -rf /tmp/airtap_test_c9", risk=2)])
    captured: list[ApprovalRequest] = []

    async def deny_and_capture(req: ApprovalRequest) -> bool:
        captured.append(req)
        return False

    res = await executor.execute_plan(plan, snap, abort_event=asyncio.Event(), on_approval=deny_and_capture)
    assert res.denied_by_user is True
    assert daemon.screenshot_calls == []
    assert len(captured) == 1
    assert captured[0].screenshot_b64 is None


@pytest.mark.asyncio
async def test_executor_handles_daemon_screenshot_error_without_crashing() -> None:
    daemon = _StubDaemon(None, RuntimeError("daemon screenshot timeout"))
    executor = SpeculativeExecutor(
        AXInspector(demo_mode=False),
        dry_run=False,
        yolo_mode=False,
        daemon=cast(NativeDaemonClient, daemon),
    )
    snap = _make_snapshot(None, "image/webp", [])
    plan = MacroPlan(goal="run rm", steps=[MacroStep(op="shell", command="rm -rf /tmp/airtap_test_c9", risk=2)])
    captured: list[ApprovalRequest] = []

    async def deny_and_capture(req: ApprovalRequest) -> bool:
        captured.append(req)
        return False

    res = await executor.execute_plan(plan, snap, abort_event=asyncio.Event(), on_approval=deny_and_capture)
    assert res.denied_by_user is True
    assert daemon.screenshot_calls == [(640, 55)]
    assert len(captured) == 1
    assert captured[0].screenshot_b64 is None


def test_post_api_approvals_auth_approve_deny_and_404(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    runtime = AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8765")
    app = create_app(runtime)

    with TestClient(app) as client:
        # 401 when missing or invalid token
        assert client.post("/api/approvals/apr_missing", json={"approved": True}).status_code == 401
        assert (
            client.post(
                "/api/approvals/apr_missing",
                headers={"Authorization": "Bearer wrong-token"},
                json={"approved": True},
            ).status_code
            == 401
        )

        # 404 when authenticated but approval_id does not exist
        not_found = client.post(
            "/api/approvals/apr_unknown",
            headers={"Authorization": f"Bearer {cfg.pair_token}"},
            json={"approved": True},
        )
        assert not_found.status_code == 404

        # 200 approve via Authorization: Bearer <token>
        loop = asyncio.new_event_loop()
        try:
            approve_fut: asyncio.Future[bool] = loop.create_future()
            deny_fut: asyncio.Future[bool] = loop.create_future()
            runtime._pending_approvals["apr_ok"] = approve_fut
            runtime._pending_approvals["apr_no"] = deny_fut

            resp_ok = client.post(
                "/api/approvals/apr_ok",
                headers={"Authorization": f"Bearer {cfg.pair_token}"},
                json={"approved": True},
            )
            assert resp_ok.status_code == 200
            assert resp_ok.json() == {"ok": True, "approval_id": "apr_ok", "approved": True}
            assert approve_fut.done() and approve_fut.result() is True

            # Already resolved returns 404
            resp_dup = client.post(
                "/api/approvals/apr_ok",
                headers={"Authorization": f"Bearer {cfg.pair_token}"},
                json={"approved": True},
            )
            assert resp_dup.status_code == 404

            # 200 deny via query token as well as bearer
            resp_no = client.post(
                f"/api/approvals/apr_no?token={cfg.pair_token}",
                json={"approved": False},
            )
            assert resp_no.status_code == 200
            assert resp_no.json() == {"ok": True, "approval_id": "apr_no", "approved": False}
            assert deny_fut.done() and deny_fut.result() is False
        finally:
            runtime._pending_approvals.clear()
            loop.close()
