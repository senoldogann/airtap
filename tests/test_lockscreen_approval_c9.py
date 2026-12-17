"""Tests for PLAN.md Step C.9: Lock-screen approval with step screenshot and REST endpoint."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient

from airtap.config import AirtapConfig
from airtap.models import ApprovalRequest, AXNode, DesktopSnapshot, MacroPlan, MacroStep
from airtap.os.executor import SpeculativeExecutor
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


class _StubInspector(AXInspector):
    """Answers each fresh snapshot with the next one queued: what the screen shows at the approval."""

    def __init__(self, fresh: list[DesktopSnapshot]) -> None:
        super().__init__(demo_mode=False)
        self.fresh = list(fresh)
        self.calls = 0

    async def snapshot_async(
        self,
        screen_size: tuple[int, int] | None = None,
        *,
        daemon: NativeDaemonClient | None = None,
        allow_ocr: bool = False,
    ) -> DesktopSnapshot:
        self.calls += 1
        return self.fresh.pop(0)


_BUTTON = AXNode(id="e1", role="AXButton", title="Run", x=0, y=0, w=50, h=20)
_PASSWORD = AXNode(id="e2", role="AXSecureTextField", title="Password", x=0, y=40, w=120, h=24)


async def _approval_for(inspector: _StubInspector, daemon: _StubDaemon, planned: DesktopSnapshot) -> ApprovalRequest:
    """Runs a one-step risky plan from the planner's snapshot `planned`, denies it, returns the request sent."""
    executor = SpeculativeExecutor(inspector, dry_run=False, yolo_mode=False, daemon=cast(NativeDaemonClient, daemon))
    plan = MacroPlan(goal="run rm", steps=[MacroStep(op="shell", command="rm -rf /tmp/airtap_test_c9", risk=2)])
    captured: list[ApprovalRequest] = []

    async def deny_and_capture(req: ApprovalRequest) -> bool:
        captured.append(req)
        return False

    res = await executor.execute_plan(plan, planned, abort_event=asyncio.Event(), on_approval=deny_and_capture)
    assert res.denied_by_user is True
    assert len(captured) == 1
    return captured[0]


@pytest.mark.asyncio
async def test_approval_shows_the_screen_now_not_the_planners_old_frame() -> None:
    daemon = _StubDaemon({"ok": True, "b64": "ZnJlc2gtc2hvdA==", "mime": "image/jpeg"}, None)
    inspector = _StubInspector([_make_snapshot(None, "image/webp", [_BUTTON]), _make_snapshot(None, "image/webp", [_BUTTON])])
    planned = _make_snapshot("b2xkLXBsYW5uZXItZnJhbWU=", "image/webp", [_BUTTON])
    req = await _approval_for(inspector, daemon, planned)
    assert daemon.screenshot_calls == [(640, 55)]
    assert req.screenshot_b64 == "ZnJlc2gtc2hvdA=="
    assert req.screenshot_mime == "image/jpeg"


@pytest.mark.asyncio
async def test_no_screenshot_when_a_secure_field_appeared_after_the_plan() -> None:
    """The planner saw no password field; one is on screen at the approval: nothing is captured."""
    daemon = _StubDaemon({"ok": True, "b64": "c2hvdWxkLW5vdC1sZWFr", "mime": "image/jpeg"}, None)
    inspector = _StubInspector([_make_snapshot(None, "image/webp", [_BUTTON, _PASSWORD])])
    req = await _approval_for(inspector, daemon, _make_snapshot(None, "image/webp", [_BUTTON]))
    assert daemon.screenshot_calls == []
    assert req.screenshot_b64 is None


@pytest.mark.asyncio
async def test_screenshot_dropped_when_a_secure_field_appears_during_the_capture() -> None:
    daemon = _StubDaemon({"ok": True, "b64": "c2hvdWxkLW5vdC1sZWFr", "mime": "image/jpeg"}, None)
    inspector = _StubInspector([_make_snapshot(None, "image/webp", [_BUTTON]), _make_snapshot(None, "image/webp", [_BUTTON, _PASSWORD])])
    req = await _approval_for(inspector, daemon, _make_snapshot(None, "image/webp", [_BUTTON]))
    assert daemon.screenshot_calls == [(640, 55)]
    assert req.screenshot_b64 is None


@pytest.mark.asyncio
async def test_approval_goes_out_without_a_picture_when_the_capture_fails() -> None:
    daemon = _StubDaemon(None, TimeoutError("daemon screenshot timeout"))
    inspector = _StubInspector([_make_snapshot(None, "image/webp", [_BUTTON])])
    req = await _approval_for(inspector, daemon, _make_snapshot(None, "image/webp", [_BUTTON]))
    assert daemon.screenshot_calls == [(640, 55)]
    assert req.screenshot_b64 is None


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


@pytest.mark.asyncio
async def test_no_screenshot_when_the_screen_cannot_be_read() -> None:
    """An empty AX snapshot cannot show that no password field is on screen: nothing is captured."""
    daemon = _StubDaemon({"ok": True, "b64": "c2hvdWxkLW5vdC1sZWFr", "mime": "image/jpeg"}, None)
    inspector = _StubInspector([_make_snapshot(None, "image/webp", [])])
    req = await _approval_for(inspector, daemon, _make_snapshot(None, "image/webp", [_BUTTON]))
    assert daemon.screenshot_calls == []
    assert req.screenshot_b64 is None
