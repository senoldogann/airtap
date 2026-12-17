"""click_ax never guesses between controls that share a fingerprint or a label."""

from __future__ import annotations

from airtap.models import AXNode, DesktopSnapshot, MacroStep
from airtap.os.executor import SpeculativeExecutor
from airtap.os.fingerprint import make_ax_fingerprint
from airtap.os.perception import AXInspector


def _node(node_id: str, x: int) -> AXNode:
    # Both rows fall in the same 72 x 45 pt grid cell of a 1440 x 900 screen.
    return AXNode(
        id=node_id,
        role="AXButton",
        title="Delete",
        x=x,
        y=300,
        w=40,
        h=20,
        fingerprint=make_ax_fingerprint("AXButton", "Delete", x, 300, 1440, 900),
    )


def _snap() -> DesktopSnapshot:
    return DesktopSnapshot(
        front_app="Mail",
        window_title="Inbox",
        screen_w=1440,
        screen_h=900,
        elements=[_node("#1", 300), _node("#2", 340)],
    )


def test_shared_fingerprint_resolves_only_through_the_ax_id() -> None:
    snap = _snap()
    assert snap.elements[0].fingerprint == snap.elements[1].fingerprint
    executor = SpeculativeExecutor(AXInspector(demo_mode=True), dry_run=True, step_pacing_ms=0)
    fp = snap.elements[1].fingerprint

    picked = executor._resolve_target_node(MacroStep(op="click_ax", ax_id="#2", ax_fingerprint=fp), snap)
    assert picked is not None and picked.id == "#2"
    # A stale id (a renumbered tree, a cached routine) leaves two candidates: the step must fail, not click #1.
    assert executor._resolve_target_node(MacroStep(op="click_ax", ax_id="#9", ax_fingerprint=fp), snap) is None
    assert executor._resolve_target_node(MacroStep(op="click_ax", label="Delete"), snap) is None
