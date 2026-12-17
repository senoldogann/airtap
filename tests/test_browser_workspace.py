"""Tests for Airtap's isolated browser workspace, Human Handoff Engine, and vault-aware forms."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest

from airtap.browser import (
    DEFAULT_DOWNLOAD_DIR,
    DEFAULT_PROFILE_DIR,
    REDACTED_PLACEHOLDER,
    BrowserWorkspace,
    ChallengeDetector,
    FormFieldSpec,
    HandoffIncompleteError,
    HandoffRequest,
    HumanHandoffEngine,
    MockBrowserDriver,
    PlaywrightBrowserDriver,
    UnsafeURLError,
    VaultAwareFormFiller,
    VaultResolutionError,
    VaultSinkCallback,
    validate_url,
)


class _ListLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(self.format(record))


async def test_multi_tab_lifecycle_and_active_fallback() -> None:
    driver = MockBrowserDriver()
    driver.register_page("https://docs.example.com", title="Docs")
    driver.register_page("https://mail.example.com", title="Mail")
    workspace = BrowserWorkspace(driver=driver, task_id="task-tabs")
    await workspace.start()

    tab1 = await workspace.open_tab("https://docs.example.com")
    tab2 = await workspace.open_tab("https://mail.example.com")

    tabs = await workspace.list_tabs()
    assert len(tabs) == 2
    active = await workspace.get_active_tab()
    assert active is not None
    assert active.tab_id == tab2.tab_id
    assert active.title == "Mail"

    switched = await workspace.switch_tab(tab1.tab_id)
    assert switched.active is True
    assert switched.tab_id == tab1.tab_id

    await workspace.close_tab(tab1.tab_id)
    remaining = await workspace.list_tabs()
    assert len(remaining) == 1
    assert remaining[0].tab_id == tab2.tab_id
    assert remaining[0].active is True

    with pytest.raises(KeyError):
        await workspace.switch_tab("tab_nonexistent")

    await workspace.close()


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "FILE:///Users/test/secrets.txt",
        "javascript:alert(1)",
        "JAVASCRIPT:void(0)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)",
        "ftp://files.example.com/archive.zip",
        "https://",
        "   ",
        "https://example.com/\nnewline",
    ],
)
async def test_unsafe_urls_blocked(bad_url: str) -> None:
    with pytest.raises(UnsafeURLError):
        validate_url(bad_url)

    workspace = BrowserWorkspace(driver=MockBrowserDriver())
    with pytest.raises(UnsafeURLError):
        await workspace.open_tab(bad_url)

    tab = await workspace.open_tab("about:blank")
    with pytest.raises(UnsafeURLError):
        await workspace.navigate(bad_url, tab_id=tab.tab_id)


def test_safe_urls_allowed() -> None:
    assert validate_url("https://github.com/senoldogann/airtap") == "https://github.com/senoldogann/airtap"
    assert validate_url("http://localhost:8000/health") == "http://localhost:8000/health"
    assert validate_url("about:blank") == "about:blank"


def test_challenge_detector_identifies_all_wall_types() -> None:
    detector = ChallengeDetector()

    cf_reason = detector.detect(url="https://protected.example.com", title="Just a moment...", dom_markers=["cf-turnstile"])
    assert cf_reason == "cloudflare_challenge"
    assert detector.detect(url="https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b") == "cloudflare_challenge"
    assert detector.detect(url="https://site.example.com/contact", dom_markers=["g-recaptcha"]) == "recaptcha"
    assert detector.detect(url="https://site.example.com/signup", html_snippet='<div class="h-captcha"></div>') == "hcaptcha"

    tfa_reason = detector.detect(
        url="https://app.example.com/2fa",
        title="Two-factor authentication",
        dom_markers=['autocomplete="one-time-code"'],
    )
    assert tfa_reason == "two_factor_auth"

    passkey_reason = detector.detect(url="https://id.example.com/auth", title="Sign in with a passkey", dom_markers=["webauthn"])
    assert passkey_reason == "passkey_prompt"

    pay_reason = detector.detect(
        url="https://checkout.stripe.com/c/pay/cs_test_123",
        title="Complete purchase",
        dom_markers=["cc-number"],
    )
    assert pay_reason == "payment_confirmation"

    login_reason = detector.detect(url="https://app.example.com/login", title="Sign in to Example", dom_markers=['type="password"'])
    assert login_reason == "login_required"

    clean_reason = detector.detect(url="https://docs.example.com/start", title="Getting Started", html_snippet="Welcome.")
    assert clean_reason is None


async def test_human_handoff_async_pause_and_resume() -> None:
    events: list[tuple[str, HandoffRequest]] = []
    handoff_started = asyncio.Event()

    async def on_event(event_name: str, request: HandoffRequest) -> None:
        events.append((event_name, request.model_copy()))
        if event_name == "handoff_required":
            handoff_started.set()

    driver = MockBrowserDriver()
    driver.register_page(
        "https://protected.example.com/dashboard",
        title="Just a moment...",
        dom_markers=["cf-turnstile"],
    )
    engine = HumanHandoffEngine(on_event=on_event, default_timeout_s=5.0)
    workspace = BrowserWorkspace(driver=driver, handoff_engine=engine, task_id="task-cf")
    tab = await workspace.open_tab("about:blank")

    nav_task = asyncio.create_task(workspace.navigate("https://protected.example.com/dashboard", tab_id=tab.tab_id))

    await asyncio.wait_for(handoff_started.wait(), timeout=2.0)
    assert not nav_task.done()

    pending = engine.list_pending()
    assert len(pending) == 1
    req = pending[0]
    assert req.reason == "cloudflare_challenge"
    assert req.domain == "protected.example.com"
    assert req.task_id == "task-cf"
    assert req.tab_id == tab.tab_id
    assert req.state == "pending"

    engine.mark_in_progress(req.handoff_id)
    in_progress = engine.get_handoff(req.handoff_id)
    assert in_progress is not None
    assert in_progress.state == "in_progress"

    # Simulate human completing the Cloudflare verification on iPhone and tapping Resume
    driver.update_tab_page(tab.tab_id, title="Dashboard", dom_markers=[])
    engine.complete_handoff(req.handoff_id)

    navigated_tab = await asyncio.wait_for(nav_task, timeout=2.0)
    assert navigated_tab.url == "https://protected.example.com/dashboard"

    resolved = engine.get_handoff(req.handoff_id)
    assert resolved is not None
    assert resolved.state == "completed"
    assert resolved.resolved_ms is not None
    assert [name for name, _ in events] == ["handoff_required", "handoff_completed"]

    summary = await workspace.extract_page_summary(tab_id=tab.tab_id)
    assert summary.detected_challenge is None


async def test_human_handoff_timeout_fails_safe() -> None:
    events: list[str] = []

    def on_event(event_name: str, _request: HandoffRequest) -> None:
        events.append(event_name)

    driver = MockBrowserDriver()
    driver.register_page(
        "https://bank.example.com/verify",
        title="Enter 6-digit verification code",
        dom_markers=["one-time-code"],
    )
    engine = HumanHandoffEngine(on_event=on_event, default_timeout_s=0.05)
    workspace = BrowserWorkspace(driver=driver, handoff_engine=engine, task_id="task-2fa")

    with pytest.raises(HandoffIncompleteError) as exc_info:
        await workspace.open_tab("https://bank.example.com/verify")

    assert exc_info.value.request.state == "timed_out"
    assert exc_info.value.request.reason == "two_factor_auth"
    assert exc_info.value.request.resolved_ms is not None
    assert events == ["handoff_required", "handoff_timed_out"]
    assert engine.list_pending() == []


async def test_human_handoff_cancel_wakes_task_cleanly() -> None:
    handoff_started = asyncio.Event()
    captured_ids: list[str] = []

    def on_event(event_name: str, request: HandoffRequest) -> None:
        if event_name == "handoff_required":
            captured_ids.append(request.handoff_id)
            handoff_started.set()

    driver = MockBrowserDriver()
    driver.register_page("https://shop.example.com/checkout", title="Confirm payment", dom_markers=["cc-number"])
    engine = HumanHandoffEngine(on_event=on_event, default_timeout_s=5.0)
    workspace = BrowserWorkspace(driver=driver, handoff_engine=engine, task_id="task-pay")

    task = asyncio.create_task(workspace.open_tab("https://shop.example.com/checkout"))
    await asyncio.wait_for(handoff_started.wait(), timeout=2.0)

    engine.cancel_handoff(captured_ids[0])
    with pytest.raises(HandoffIncompleteError) as exc_info:
        await asyncio.wait_for(task, timeout=2.0)

    assert exc_info.value.request.state == "cancelled"
    assert exc_info.value.request.reason == "payment_confirmation"


async def test_vault_aware_form_filler_async_resolver_no_secret_leakage() -> None:
    secret_password = "super-secret-password-9981!"
    secret_pin = "482910"
    resolver_calls: list[tuple[str, str]] = []

    async def resolve_for_sink(ref: str, domain: str, sink_fn: VaultSinkCallback) -> None:
        resolver_calls.append((ref, domain))
        assert ref == "vault://passwords/github"
        assert domain == "github.com"
        res = sink_fn(secret_password)
        if res is not None:
            await res

    driver = MockBrowserDriver()
    driver.register_page("https://github.com/settings/profile", title="Profile Settings")
    workspace = BrowserWorkspace(driver=driver, auto_handoff=False)
    tab = await workspace.open_tab("https://github.com/settings/profile", check_challenges=False)

    log_handler = _ListLogHandler()
    forms_logger = logging.getLogger("airtap.browser.forms")
    forms_logger.addHandler(log_handler)
    forms_logger.setLevel(logging.DEBUG)
    try:
        filler = VaultAwareFormFiller(workspace=workspace, resolve_for_sink=resolve_for_sink)
        result = await filler.fill_form(
            [
                FormFieldSpec(label="Username", literal_value="octocat"),
                FormFieldSpec(label="Password", vault_ref="vault://passwords/github"),
                FormFieldSpec(label="Recovery PIN", literal_value=secret_pin, sensitive=True),
            ],
            tab_id=tab.tab_id,
        )
    finally:
        forms_logger.removeHandler(log_handler)

    assert result.all_succeeded is True
    assert result.domain == "github.com"
    assert resolver_calls == [("vault://passwords/github", "github.com")]

    # Secret reached the browser sink
    assert driver.filled_fields[tab.tab_id]["Username"] == "octocat"
    assert driver.filled_fields[tab.tab_id]["Password"] == secret_password
    assert driver.filled_fields[tab.tab_id]["Recovery PIN"] == secret_pin

    # Secret NEVER appears in result payloads or logs
    serialized = result.model_dump_json()
    assert secret_password not in serialized
    assert secret_pin not in serialized
    assert result.fields[0].redacted_value == "octocat"
    assert result.fields[1].redacted_value == REDACTED_PLACEHOLDER
    assert result.fields[2].redacted_value == REDACTED_PLACEHOLDER

    joined_logs = "\n".join(log_handler.messages)
    assert secret_password not in joined_logs
    assert secret_pin not in joined_logs


async def test_vault_aware_form_filler_sync_resolver_and_errors() -> None:
    secret_token = "tok_live_never_log_this"

    def sync_resolve_for_sink(ref: str, domain: str, sink_fn: VaultSinkCallback) -> None:
        assert ref == "vault://api_keys/linear"
        assert domain == "linear.app"
        sink_fn(secret_token)

    driver = MockBrowserDriver()
    driver.register_page("https://linear.app/settings", title="Linear Settings")
    workspace = BrowserWorkspace(driver=driver, auto_handoff=False)
    tab = await workspace.open_tab("https://linear.app/settings", check_challenges=False)

    filler = VaultAwareFormFiller(workspace=workspace, resolve_for_sink=sync_resolve_for_sink)
    result = await filler.fill_form([FormFieldSpec(label="API Key", vault_ref="vault://api_keys/linear")], tab_id=tab.tab_id)
    assert result.all_succeeded is True
    assert driver.filled_fields[tab.tab_id]["API Key"] == secret_token
    assert secret_token not in result.model_dump_json()

    # Missing resolver must fail closed
    filler_no_resolver = VaultAwareFormFiller(workspace=workspace)
    with pytest.raises(VaultResolutionError):
        await filler_no_resolver.fill_form([FormFieldSpec(label="API Key", vault_ref="vault://api_keys/linear")], tab_id=tab.tab_id)


def test_form_field_spec_validation() -> None:
    with pytest.raises(ValueError):
        FormFieldSpec(label="Email")
    with pytest.raises(ValueError):
        FormFieldSpec(label="Password", vault_ref="vault://passwords/a", literal_value="abc")
    with pytest.raises(ValueError):
        FormFieldSpec(label="Password", vault_ref="not-a-vault-ref")

    spec = FormFieldSpec(label="Password", vault_ref="vault://passwords/github")
    assert spec.sensitive is True


def test_playwright_driver_lazy_import_and_default_paths() -> None:
    driver = PlaywrightBrowserDriver()
    assert driver.profile_dir == DEFAULT_PROFILE_DIR
    assert driver.download_dir == DEFAULT_DOWNLOAD_DIR

    custom = PlaywrightBrowserDriver(profile_dir=Path("/tmp/airtap-profile"), download_dir=Path("/tmp/airtap-dl"), headless=True)
    assert custom.profile_dir == Path("/tmp/airtap-profile")
    assert custom.download_dir == Path("/tmp/airtap-dl")
    assert custom.headless is True
