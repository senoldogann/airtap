"""Navigation succeeds only when the supported foreground tab reaches the requested address."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from airtap.models import AXNode, DesktopSnapshot, ExpectAssertion, MacroStep
from airtap.os import executor as executor_module
from airtap.os.browser import CHROME_BUNDLE_ID, SAFARI_BUNDLE_ID, BrowserUrlError
from airtap.os.executor import SpeculativeExecutor
from airtap.os.perception import AXInspector

TARGET = "weekly-summary"
SOURCE = "http://127.0.0.1:8765/calendar"


async def _verify(
    monkeypatch: pytest.MonkeyPatch,
    snap: DesktopSnapshot,
    assertion: ExpectAssertion,
    addresses: list[str] | BrowserUrlError,
    *,
    cancel: bool = False,
    after_read: DesktopSnapshot | None = None,
) -> tuple[bool, str, list[str]]:
    clock = 100.0
    abort = asyncio.Event()
    calls: list[str] = []
    inspector = AXInspector(demo_mode=True)

    async def snapshot(*_args: object, **_kwargs: object) -> DesktopSnapshot:
        return after_read if calls and after_read is not None else snap

    monkeypatch.setattr(inspector, "snapshot_async", snapshot)
    executor = SpeculativeExecutor(inspector, dry_run=False)
    monkeypatch.setattr(executor_module, "time", SimpleNamespace(perf_counter=lambda: clock, monotonic=lambda: clock))

    async def advance(seconds: float, _abort: asyncio.Event) -> None:
        nonlocal clock
        clock += seconds

    async def front(bundle: str, _timeout_s: float) -> str:
        calls.append(bundle)
        if cancel:
            abort.set()
        if isinstance(addresses, BrowserUrlError):
            raise addresses
        return addresses[min(len(calls), len(addresses)) - 1]

    monkeypatch.setattr(executor, "_interruptible_sleep", advance)
    monkeypatch.setattr(executor_module, "front_url", front)
    if snap.bundle_id != SAFARI_BUNDLE_ID:
        import airtap.os.cdp as cdp

        # No discovery or browser connection: an older version might accept the wrong tab.
        monkeypatch.setattr(cdp, "get_chrome_active_url", AsyncMock(return_value=SOURCE + "/" + TARGET))
    before = snap.model_copy(update={"ax_hash": "source"})
    ok, reason, _ = await executor._verify_expect(MacroStep(op="click_ax", ax_id="#1", expect=assertion), before, abort, run_dry=False)
    return ok, reason, calls


def _screen(bundle: str = SAFARI_BUNDLE_ID, ax_hash: str = "changed") -> DesktopSnapshot:
    return DesktopSnapshot(
        front_app="A browser",
        bundle_id=bundle,
        window_title=TARGET,
        ax_hash=ax_hash,
        elements=[AXNode(id="#2", role="AXSearchField", value=TARGET, x=1, y=1, w=10, h=10)],
    )


@pytest.mark.parametrize("with_ax_change", [False, True])
async def test_visible_search_text_and_ax_changes_do_not_prove_a_destination(monkeypatch: pytest.MonkeyPatch, with_ax_change: bool) -> None:
    ok, reason, calls = await _verify(monkeypatch, _screen(), ExpectAssertion(ax_changed=with_ax_change, url_contains=TARGET), [SOURCE])
    assert not ok and "URL" in reason
    assert calls


async def test_waits_until_the_actual_active_address_matches(monkeypatch: pytest.MonkeyPatch) -> None:
    address = SOURCE + "/weekly%2Dsummary"
    ok, reason, calls = await _verify(monkeypatch, _screen(), ExpectAssertion(ax_changed=True, url_contains=TARGET), [SOURCE, address])
    assert ok and not reason
    assert calls == [SAFARI_BUNDLE_ID, SAFARI_BUNDLE_ID]


async def test_destination_match_does_not_override_another_assertion(monkeypatch: pytest.MonkeyPatch) -> None:
    ok, reason, _ = await _verify(
        monkeypatch, _screen(ax_hash="source"), ExpectAssertion(ax_changed=True, url_contains=TARGET), [SOURCE + "/" + TARGET]
    )
    assert not ok and "AX hash" in reason


@pytest.mark.parametrize("bundle", [CHROME_BUNDLE_ID, "org.mozilla.firefox"])
async def test_wrong_tab_from_discovery_does_not_count_as_the_front_url(monkeypatch: pytest.MonkeyPatch, bundle: str) -> None:
    ok, reason, calls = await _verify(monkeypatch, _screen(bundle), ExpectAssertion(url_contains=TARGET), [])
    assert not ok and "URL" in reason
    assert calls == []


async def test_fails_without_an_authoritative_address(monkeypatch: pytest.MonkeyPatch) -> None:
    ok, reason, calls = await _verify(monkeypatch, _screen(), ExpectAssertion(url_contains=TARGET), BrowserUrlError("test denial"))
    assert not ok and "URL" in reason
    assert calls == [SAFARI_BUNDLE_ID]


async def test_stop_during_address_read_cannot_certify_completion(monkeypatch: pytest.MonkeyPatch) -> None:
    ok, reason, calls = await _verify(monkeypatch, _screen(), ExpectAssertion(url_contains=TARGET), [SOURCE + "/" + TARGET], cancel=True)
    assert not ok and "Aborted" in reason
    assert calls == [SAFARI_BUNDLE_ID]


@pytest.mark.parametrize("focus_changed", [False, True])
async def test_a_matching_safari_url_requires_the_rest_of_the_state_to_still_match(
    monkeypatch: pytest.MonkeyPatch, focus_changed: bool
) -> None:
    after_read = _screen(CHROME_BUNDLE_ID) if focus_changed else _screen(ax_hash="source")
    ok, reason, calls = await _verify(
        monkeypatch, _screen(), ExpectAssertion(ax_changed=True, url_contains=TARGET), [SOURCE + "/" + TARGET], after_read=after_read
    )
    assert not ok and ("URL" in reason if focus_changed else "AX hash" in reason)
    assert calls == [SAFARI_BUNDLE_ID]


@pytest.mark.parametrize("fresh_address", [SOURCE, f"{SOURCE}/{TARGET}"])
async def test_safari_title_change_requires_a_fresh_url_read(monkeypatch: pytest.MonkeyPatch, fresh_address: str) -> None:
    changed_tab = _screen().model_copy(update={"window_title": "Calendar"})
    ok, reason, calls = await _verify(
        monkeypatch, _screen(), ExpectAssertion(url_contains=TARGET), [f"{SOURCE}/{TARGET}", fresh_address], after_read=changed_tab
    )
    assert ok == (fresh_address != SOURCE)
    assert bool(reason) == (fresh_address == SOURCE)
    assert calls == [SAFARI_BUNDLE_ID, SAFARI_BUNDLE_ID]
