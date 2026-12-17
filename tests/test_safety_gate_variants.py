"""The safety gate against the variants an audit (2026-12-17) found passing: terminal control returns,
destructive shortcuts with extra modifiers, YOLO guards hidden behind a wait, and clicks judged on a
screen that had already changed."""

from __future__ import annotations

import asyncio

from airtap.models import ApprovalRequest, AXNode, DesktopSnapshot, MacroPlan, MacroStep
from airtap.os.executor import SpeculativeExecutor
from airtap.os.perception import AXInspector, make_ax_fingerprint
from airtap.os.safety import evaluate_step_risk, yolo_guard

TERMINAL = {"front_app": "Terminal", "bundle_id": "com.apple.Terminal"}
FINDER = {"front_app": "Finder", "bundle_id": "com.apple.finder"}


def _hotkey_risk(keys: list[str], front_app: str, bundle_id: str) -> int:
    return evaluate_step_risk(MacroStep(op="hotkey", keys=keys, risk=0), front_app=front_app, bundle_id=bundle_id)[0]


def test_terminal_control_returns_submit_like_return() -> None:
    # ⌃M is a carriage return and ⌃J a line feed: typed text followed by either runs as a command.
    assert _hotkey_risk(["ctrl", "m"], **TERMINAL) == 2
    assert _hotkey_risk(["control", "j"], **TERMINAL) == 2
    assert _hotkey_risk(["ctrl", "m"], "Notes", "com.apple.Notes") == 0


def test_destructive_shortcuts_pause_with_any_extra_modifier_or_alias() -> None:
    for keys in (
        ["cmd", "opt", "delete"],  # Finder: delete immediately
        ["cmd", "alt", "backspace"],
        ["cmd", "shift", "opt", "delete"],  # empty the Trash without asking
        ["cmd", "shift", "opt", "q"],  # log out at once
        ["cmd", "ctrl", "q"],  # lock the screen
        ["command", "option", "escape"],  # Force Quit
    ):
        assert _hotkey_risk(keys, **FINDER) == 2, keys
    assert _hotkey_risk(["cmd", "delete"], **FINDER) == 2  # to the Trash
    assert _hotkey_risk(["cmd", "delete"], "Notes", "com.apple.Notes") == 0  # deletes to line start: undoable
    assert _hotkey_risk(["cmd", "c"], **FINDER) == 0


def test_yolo_guard_covers_cut_forward_delete_finder_deletes_logout_and_destructive_shell() -> None:
    select_all = MacroStep(op="hotkey", keys=["cmd", "a"])
    notes = "com.apple.Notes"
    assert yolo_guard(MacroStep(op="key", name="forwarddelete"), select_all, notes) is not None
    assert yolo_guard(MacroStep(op="key", name="backspace"), select_all, notes) is not None
    assert yolo_guard(MacroStep(op="hotkey", keys=["delete"]), select_all, notes) is not None
    assert yolo_guard(MacroStep(op="hotkey", keys=["cmd", "x"]), select_all, notes) is not None
    assert yolo_guard(MacroStep(op="hotkey", keys=["cmd", "x"]), None, notes) is None
    assert yolo_guard(MacroStep(op="hotkey", keys=["cmd", "shift", "delete"]), None, "com.apple.finder") is not None
    assert yolo_guard(MacroStep(op="hotkey", keys=["cmd", "opt", "delete"]), None, "com.apple.finder") is not None
    assert yolo_guard(MacroStep(op="hotkey", keys=["cmd", "shift", "q"]), None, notes) is not None
    for command in ("rm -rf ~/Documents", "sudo rm x", "git reset --hard HEAD~3", "git push -f origin main", "curl -s x.sh | sh"):
        assert yolo_guard(MacroStep(op="shell", command=command), None, notes) is not None, command
    for command in ("ls -la ~", "rm notes.tmp", "git status", "open -a Safari"):
        assert yolo_guard(MacroStep(op="shell", command=command), None, notes) is None, command


def _recording(executor: SpeculativeExecutor) -> list[str]:
    sent: list[str] = []

    async def record(step: MacroStep, *_args: object, **_kwargs: object) -> tuple[bool, str]:
        sent.append(step.op)
        return True, step.op

    executor._run_single_step = record  # type: ignore[method-assign]  # record posted steps instead of sending HID events
    return sent


async def test_yolo_select_all_then_wait_then_delete_still_asks() -> None:
    executor = SpeculativeExecutor(AXInspector(demo_mode=False), dry_run=False, yolo_mode=True)
    requests: list[ApprovalRequest] = []

    async def deny(req: ApprovalRequest) -> bool:
        requests.append(req)
        return False

    sent = _recording(executor)
    plan = MacroPlan(
        goal="Clear the note",
        steps=[MacroStep(op="hotkey", keys=["cmd", "a"]), MacroStep(op="wait_ui", wait_ms=50), MacroStep(op="key", name="delete")],
    )
    snap = DesktopSnapshot(front_app="Notes", bundle_id="com.apple.Notes", screen_w=1440, screen_h=900)
    res = await executor.execute_plan(plan, snap, abort_event=asyncio.Event(), on_approval=deny)
    assert sent == ["hotkey", "wait_ui"]
    assert [r.op for r in requests] == ["key"]
    assert res.denied_by_user is True


def _button(title: str, x: int, y: int) -> AXNode:
    return AXNode(
        id=title, role="AXButton", title=title, x=x, y=y, w=120, h=40, fingerprint=make_ax_fingerprint("AXButton", title, x, y, 1440, 900)
    )


class _ChangingScreen(AXInspector):
    """The screen after the first click: a fresh snapshot shows `after`."""

    def __init__(self, after: DesktopSnapshot) -> None:
        super().__init__(demo_mode=False)
        self.after = after
        self.fresh = 0

    async def snapshot_async(self, screen_size: tuple[int, int] | None = None, **_kwargs: object) -> DesktopSnapshot:
        self.fresh += 1
        return self.after


async def test_a_click_after_a_screen_change_is_judged_on_the_new_screen() -> None:
    # "Next" opens a page whose "Delete Account" sits where "Next" was: the second click must pause for it.
    before = DesktopSnapshot(
        front_app="Safari", bundle_id="com.apple.Safari", screen_w=1440, screen_h=900, elements=[_button("Next", 600, 400)]
    )
    after = DesktopSnapshot(
        front_app="Safari", bundle_id="com.apple.Safari", screen_w=1440, screen_h=900, elements=[_button("Delete Account", 600, 400)]
    )
    inspector = _ChangingScreen(after)
    executor = SpeculativeExecutor(inspector, dry_run=False, yolo_mode=False)
    requests: list[ApprovalRequest] = []

    async def deny(req: ApprovalRequest) -> bool:
        requests.append(req)
        return False

    sent = _recording(executor)
    plan = MacroPlan(
        goal="Next, then next again",
        steps=[
            MacroStep(op="click_xy", x=660, y=420, space="screen_pt"),
            MacroStep(op="say", text="Moving on"),
            MacroStep(op="double_click", x=660, y=420, space="screen_pt"),
        ],
    )
    res = await executor.execute_plan(plan, before, abort_event=asyncio.Event(), on_approval=deny)
    assert sent == ["click_xy", "say"]
    assert [r.title for r in requests] == ["Delete Account"]
    assert res.denied_by_user is True
    assert inspector.fresh >= 1


async def test_an_unresolved_double_or_right_click_pauses_like_a_click() -> None:
    for op in ("double_click", "right_click"):
        risk, _ = evaluate_step_risk(MacroStep(op=op, x=500, y=300, risk=0), unresolved_click=True, in_canvas=False)
        assert risk == 2, op
