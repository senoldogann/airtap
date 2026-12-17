"""Isolated multi-tab BrowserWorkspace with semantic locators and Human Handoff integration."""

from __future__ import annotations

import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from airtap.browser.handoff import (
    ChallengeDetector,
    HandoffIncompleteError,
    HandoffReason,
    HandoffRequest,
    HumanHandoffEngine,
    extract_domain,
)

DEFAULT_PROFILE_DIR = Path.home() / ".airtap" / "browser-profile"
DEFAULT_DOWNLOAD_DIR = Path.home() / ".airtap" / "downloads"
ALLOWED_URL_SCHEMES = frozenset({"http", "https"})


def _now_ms() -> int:
    return int(time.time() * 1000)


class UnsafeURLError(ValueError):
    """Raised when a URL uses a blocked or malformed scheme (e.g. file:// or javascript:)."""


def validate_url(url: str) -> str:
    """Validate that a navigation URL is safe (http/https with host, or about:blank)."""
    cleaned = url.strip()
    if not cleaned:
        raise UnsafeURLError("URL must not be empty")
    if any(ord(ch) < 32 for ch in cleaned):
        raise UnsafeURLError("URL contains control characters")

    if cleaned.lower() == "about:blank":
        return "about:blank"

    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_URL_SCHEMES:
        raise UnsafeURLError(f"Blocked URL scheme '{scheme or '<missing>'}'; only http and https are allowed")
    if not parsed.netloc:
        raise UnsafeURLError(f"URL '{cleaned}' is missing a network host")
    return cleaned


class BrowserTab(BaseModel):
    """Metadata for a single tab managed by ``BrowserWorkspace``."""

    tab_id: str = Field(default_factory=lambda: f"tab_{uuid.uuid4().hex[:8]}")
    url: str = "about:blank"
    title: str = ""
    active: bool = False
    last_used_ms: int = Field(default_factory=_now_ms)


class PageSummary(BaseModel):
    """Compact semantic summary of a tab's current page state."""

    tab_id: str
    url: str
    domain: str
    title: str
    text_excerpt: str = ""
    interactive_elements: list[str] = Field(default_factory=list)
    dom_markers: list[str] = Field(default_factory=list)
    detected_challenge: HandoffReason | None = None


@runtime_checkable
class BrowserDriver(Protocol):
    """Protocol implemented by both ``MockBrowserDriver`` and ``PlaywrightBrowserDriver``."""

    async def start(self) -> None: ...

    async def close(self) -> None: ...

    async def open_tab(self, url: str = "about:blank") -> BrowserTab: ...

    async def switch_tab(self, tab_id: str) -> BrowserTab: ...

    async def close_tab(self, tab_id: str) -> None: ...

    async def list_tabs(self) -> list[BrowserTab]: ...

    async def navigate(self, tab_id: str, url: str) -> BrowserTab: ...

    async def click_semantic(
        self,
        tab_id: str,
        *,
        role: str | None = None,
        name: str | None = None,
        text: str | None = None,
        label: str | None = None,
    ) -> None: ...

    async def fill_semantic(
        self,
        tab_id: str,
        value: str,
        *,
        label: str | None = None,
        placeholder: str | None = None,
        role: str | None = None,
        name: str | None = None,
        selector_hint: str | None = None,
    ) -> None: ...

    async def get_page_snapshot(self, tab_id: str) -> PageSummary: ...


class _MockPageState(BaseModel):
    url: str = "about:blank"
    title: str = ""
    text_excerpt: str = ""
    interactive_elements: list[str] = Field(default_factory=list)
    dom_markers: list[str] = Field(default_factory=list)


class MockBrowserDriver:
    """In-memory ``BrowserDriver`` for unit tests and ``airtap demo``."""

    def __init__(self) -> None:
        self.started: bool = False
        self._tabs: dict[str, BrowserTab] = {}
        self._tab_pages: dict[str, _MockPageState] = {}
        self._registered_pages: dict[str, _MockPageState] = {}
        self.clicked_actions: list[tuple[str, str]] = []
        self.filled_fields: dict[str, dict[str, str]] = {}

    def register_page(
        self,
        url: str,
        *,
        title: str = "",
        text_excerpt: str = "",
        interactive_elements: Sequence[str] = (),
        dom_markers: Sequence[str] = (),
    ) -> None:
        """Register synthetic page state returned when navigating to ``url``."""
        validated = validate_url(url)
        self._registered_pages[validated] = _MockPageState(
            url=validated,
            title=title,
            text_excerpt=text_excerpt,
            interactive_elements=list(interactive_elements),
            dom_markers=list(dom_markers),
        )

    def update_tab_page(
        self,
        tab_id: str,
        *,
        url: str | None = None,
        title: str | None = None,
        text_excerpt: str | None = None,
        interactive_elements: Sequence[str] | None = None,
        dom_markers: Sequence[str] | None = None,
    ) -> None:
        """Mutate an open tab's synthetic page state (e.g. after human verification completes)."""
        tab = self._require_tab(tab_id)
        page = self._tab_pages[tab_id]
        if url is not None:
            validated = validate_url(url)
            tab.url = validated
            page.url = validated
        if title is not None:
            tab.title = title
            page.title = title
        if text_excerpt is not None:
            page.text_excerpt = text_excerpt
        if interactive_elements is not None:
            page.interactive_elements = list(interactive_elements)
        if dom_markers is not None:
            page.dom_markers = list(dom_markers)
        tab.last_used_ms = _now_ms()

    async def start(self) -> None:
        self.started = True

    async def close(self) -> None:
        self.started = False
        self._tabs.clear()
        self._tab_pages.clear()

    async def open_tab(self, url: str = "about:blank") -> BrowserTab:
        validated = validate_url(url)
        for existing in self._tabs.values():
            existing.active = False

        page = self._lookup_page(validated)
        tab = BrowserTab(url=validated, title=page.title, active=True, last_used_ms=_now_ms())
        self._tabs[tab.tab_id] = tab
        self._tab_pages[tab.tab_id] = page
        self.filled_fields.setdefault(tab.tab_id, {})
        return tab.model_copy()

    async def switch_tab(self, tab_id: str) -> BrowserTab:
        target = self._require_tab(tab_id)
        for existing in self._tabs.values():
            existing.active = existing.tab_id == tab_id
        target.last_used_ms = _now_ms()
        return target.model_copy()

    async def close_tab(self, tab_id: str) -> None:
        target = self._require_tab(tab_id)
        was_active = target.active
        del self._tabs[tab_id]
        del self._tab_pages[tab_id]
        self.filled_fields.pop(tab_id, None)
        if was_active and self._tabs:
            most_recent = max(self._tabs.values(), key=lambda t: t.last_used_ms)
            most_recent.active = True

    async def list_tabs(self) -> list[BrowserTab]:
        return [tab.model_copy() for tab in self._tabs.values()]

    async def navigate(self, tab_id: str, url: str) -> BrowserTab:
        validated = validate_url(url)
        tab = self._require_tab(tab_id)
        page = self._lookup_page(validated)
        tab.url = validated
        tab.title = page.title
        tab.last_used_ms = _now_ms()
        self._tab_pages[tab_id] = page
        return tab.model_copy()

    async def click_semantic(
        self,
        tab_id: str,
        *,
        role: str | None = None,
        name: str | None = None,
        text: str | None = None,
        label: str | None = None,
    ) -> None:
        tab = self._require_tab(tab_id)
        target = name or label or text or role or "element"
        self.clicked_actions.append((tab_id, target))
        tab.last_used_ms = _now_ms()

    async def fill_semantic(
        self,
        tab_id: str,
        value: str,
        *,
        label: str | None = None,
        placeholder: str | None = None,
        role: str | None = None,
        name: str | None = None,
        selector_hint: str | None = None,
    ) -> None:
        tab = self._require_tab(tab_id)
        key = label or placeholder or name or selector_hint or role or "field"
        self.filled_fields.setdefault(tab_id, {})[key] = value
        tab.last_used_ms = _now_ms()

    async def get_page_snapshot(self, tab_id: str) -> PageSummary:
        tab = self._require_tab(tab_id)
        page = self._tab_pages[tab_id]
        return PageSummary(
            tab_id=tab_id,
            url=tab.url,
            domain=extract_domain(tab.url),
            title=page.title or tab.title,
            text_excerpt=page.text_excerpt,
            interactive_elements=list(page.interactive_elements),
            dom_markers=list(page.dom_markers),
        )

    def _lookup_page(self, url: str) -> _MockPageState:
        registered = self._registered_pages.get(url)
        if registered is not None:
            return registered.model_copy(deep=True)
        domain = extract_domain(url)
        title = domain or "New Tab"
        return _MockPageState(url=url, title=title)

    def _require_tab(self, tab_id: str) -> BrowserTab:
        tab = self._tabs.get(tab_id)
        if tab is None:
            raise KeyError(f"Unknown tab_id: {tab_id}")
        return tab


class PlaywrightBrowserDriver:
    """Persistent Playwright browser driver using lazy imports and semantic locators."""

    def __init__(
        self,
        *,
        profile_dir: Path | None = None,
        download_dir: Path | None = None,
        headless: bool = False,
        action_timeout_ms: float = 15_000.0,
    ) -> None:
        self.profile_dir = (profile_dir or DEFAULT_PROFILE_DIR).expanduser()
        self.download_dir = (download_dir or DEFAULT_DOWNLOAD_DIR).expanduser()
        self.headless = headless
        self.action_timeout_ms = action_timeout_ms
        self._playwright: Any = None
        self._context: Any = None
        self._pages: dict[str, Any] = {}
        self._tabs: dict[str, BrowserTab] = {}

    async def start(self) -> None:
        """Lazily import Playwright and launch a persistent isolated browser profile."""
        if self._context is not None:
            return

        from playwright.async_api import async_playwright

        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.download_dir.mkdir(parents=True, exist_ok=True)

        self._playwright = await async_playwright().start()
        self._context = await self._playwright.chromium.launch_persistent_context(
            user_data_dir=str(self.profile_dir),
            headless=self.headless,
            accept_downloads=True,
            downloads_path=str(self.download_dir),
        )
        self._context.set_default_timeout(self.action_timeout_ms)

        for idx, existing_page in enumerate(self._context.pages):
            tab_id = f"tab_{uuid.uuid4().hex[:8]}"
            self._pages[tab_id] = existing_page
            self._tabs[tab_id] = BrowserTab(
                tab_id=tab_id,
                url=existing_page.url or "about:blank",
                title=await existing_page.title(),
                active=idx == 0,
                last_used_ms=_now_ms(),
            )

    async def close(self) -> None:
        """Close the persistent browser context and stop Playwright."""
        if self._context is not None:
            await self._context.close()
            self._context = None
        if self._playwright is not None:
            await self._playwright.stop()
            self._playwright = None
        self._pages.clear()
        self._tabs.clear()

    async def open_tab(self, url: str = "about:blank") -> BrowserTab:
        validated = validate_url(url)
        await self.start()
        assert self._context is not None

        page = await self._context.new_page()
        if validated != "about:blank":
            await page.goto(validated, wait_until="domcontentloaded")

        for existing in self._tabs.values():
            existing.active = False

        tab_id = f"tab_{uuid.uuid4().hex[:8]}"
        tab = BrowserTab(
            tab_id=tab_id,
            url=page.url or validated,
            title=await page.title(),
            active=True,
            last_used_ms=_now_ms(),
        )
        self._pages[tab_id] = page
        self._tabs[tab_id] = tab
        return tab.model_copy()

    async def switch_tab(self, tab_id: str) -> BrowserTab:
        page = self._require_page(tab_id)
        await page.bring_to_front()
        for existing in self._tabs.values():
            existing.active = existing.tab_id == tab_id
        tab = self._tabs[tab_id]
        tab.url = page.url or tab.url
        tab.title = await page.title()
        tab.last_used_ms = _now_ms()
        return tab.model_copy()

    async def close_tab(self, tab_id: str) -> None:
        page = self._require_page(tab_id)
        was_active = self._tabs[tab_id].active
        await page.close()
        del self._pages[tab_id]
        del self._tabs[tab_id]
        if was_active and self._tabs:
            most_recent = max(self._tabs.values(), key=lambda t: t.last_used_ms)
            most_recent.active = True

    async def list_tabs(self) -> list[BrowserTab]:
        return [tab.model_copy() for tab in self._tabs.values()]

    async def navigate(self, tab_id: str, url: str) -> BrowserTab:
        validated = validate_url(url)
        page = self._require_page(tab_id)
        await page.goto(validated, wait_until="domcontentloaded")
        tab = self._tabs[tab_id]
        tab.url = page.url or validated
        tab.title = await page.title()
        tab.last_used_ms = _now_ms()
        return tab.model_copy()

    async def click_semantic(
        self,
        tab_id: str,
        *,
        role: str | None = None,
        name: str | None = None,
        text: str | None = None,
        label: str | None = None,
    ) -> None:
        page = self._require_page(tab_id)
        if role is not None:
            locator = page.get_by_role(role, name=name) if name is not None else page.get_by_role(role)
        elif label is not None:
            locator = page.get_by_label(label)
        elif text is not None:
            locator = page.get_by_text(text)
        elif name is not None:
            locator = page.get_by_role("button", name=name)
        else:
            raise ValueError("At least one semantic locator (role, name, text, or label) must be provided")

        await locator.first.click(timeout=self.action_timeout_ms)
        self._tabs[tab_id].last_used_ms = _now_ms()

    async def fill_semantic(
        self,
        tab_id: str,
        value: str,
        *,
        label: str | None = None,
        placeholder: str | None = None,
        role: str | None = None,
        name: str | None = None,
        selector_hint: str | None = None,
    ) -> None:
        page = self._require_page(tab_id)
        if label is not None:
            locator = page.get_by_label(label)
        elif placeholder is not None:
            locator = page.get_by_placeholder(placeholder)
        elif role is not None:
            locator = page.get_by_role(role, name=name) if name is not None else page.get_by_role(role)
        elif selector_hint is not None:
            locator = page.locator(selector_hint)
        else:
            raise ValueError("At least one locator (label, placeholder, role, or selector_hint) must be provided")

        await locator.first.fill(value, timeout=self.action_timeout_ms)
        self._tabs[tab_id].last_used_ms = _now_ms()

    async def get_page_snapshot(self, tab_id: str) -> PageSummary:
        page = self._require_page(tab_id)
        url = page.url or "about:blank"
        title = await page.title()
        inspection: dict[str, Any] = await page.evaluate(
            """() => {
                const markers = [];
                const checks = [
                    ['.cf-turnstile, iframe[src*="challenges.cloudflare.com"]', 'cf-turnstile'],
                    ['.g-recaptcha, iframe[src*="google.com/recaptcha"]', 'g-recaptcha'],
                    ['.h-captcha, iframe[src*="hcaptcha.com"]', 'h-captcha'],
                    ['input[autocomplete="one-time-code"]', 'one-time-code'],
                    ['input[type="password"]', 'type="password"'],
                    ['input[autocomplete="cc-number"]', 'cc-number'],
                ];
                for (const [sel, label] of checks) {
                    if (document.querySelector(sel)) markers.push(label);
                }
                const interactive = Array.from(
                    document.querySelectorAll('button, a[href], input, select, textarea')
                ).slice(0, 25).map((el) => (
                    el.getAttribute('aria-label') || el.textContent || el.getAttribute('placeholder') || el.tagName
                ).trim()).filter(Boolean);
                const bodyText = (document.body && document.body.innerText ? document.body.innerText : '').trim().slice(0, 500);
                return { markers, interactive, bodyText };
            }"""
        )
        return PageSummary(
            tab_id=tab_id,
            url=url,
            domain=extract_domain(url),
            title=title,
            text_excerpt=str(inspection.get("bodyText", "")),
            interactive_elements=[str(item) for item in inspection.get("interactive", [])],
            dom_markers=[str(item) for item in inspection.get("markers", [])],
        )

    def _require_page(self, tab_id: str) -> Any:
        page = self._pages.get(tab_id)
        if page is None:
            raise KeyError(f"Unknown tab_id: {tab_id}")
        return page


class BrowserWorkspace:
    """High-level multi-tab browser controller with automatic ChallengeDetector + HumanHandoffEngine."""

    def __init__(
        self,
        driver: BrowserDriver | None = None,
        handoff_engine: HumanHandoffEngine | None = None,
        detector: ChallengeDetector | None = None,
        *,
        task_id: str = "default",
        auto_handoff: bool = True,
        raise_on_incomplete_handoff: bool = True,
    ) -> None:
        self.driver: BrowserDriver = driver if driver is not None else MockBrowserDriver()
        self.handoff_engine: HumanHandoffEngine = handoff_engine if handoff_engine is not None else HumanHandoffEngine()
        self.detector: ChallengeDetector = detector if detector is not None else ChallengeDetector()
        self.task_id = task_id
        self.auto_handoff = auto_handoff
        self.raise_on_incomplete_handoff = raise_on_incomplete_handoff

    async def start(self) -> None:
        await self.driver.start()

    async def close(self) -> None:
        await self.driver.close()

    async def open_tab(self, url: str = "about:blank", *, check_challenges: bool = True) -> BrowserTab:
        validated = validate_url(url)
        tab = await self.driver.open_tab(validated)
        if check_challenges and validated != "about:blank":
            await self._check_and_handoff(tab.tab_id)
        return tab

    async def switch_tab(self, tab_id: str) -> BrowserTab:
        return await self.driver.switch_tab(tab_id)

    async def close_tab(self, tab_id: str) -> None:
        await self.driver.close_tab(tab_id)

    async def list_tabs(self) -> list[BrowserTab]:
        return await self.driver.list_tabs()

    async def get_active_tab(self) -> BrowserTab | None:
        tabs = await self.driver.list_tabs()
        for tab in tabs:
            if tab.active:
                return tab
        return tabs[0] if tabs else None

    async def navigate(
        self,
        url: str,
        *,
        tab_id: str | None = None,
        check_challenges: bool = True,
    ) -> BrowserTab:
        validated = validate_url(url)
        resolved_tab_id = await self._resolve_tab_id(tab_id)
        tab = await self.driver.navigate(resolved_tab_id, validated)
        if check_challenges:
            await self._check_and_handoff(resolved_tab_id)
        return tab

    async def click_semantic(
        self,
        *,
        tab_id: str | None = None,
        role: str | None = None,
        name: str | None = None,
        text: str | None = None,
        label: str | None = None,
        check_challenges: bool = True,
    ) -> None:
        resolved_tab_id = await self._resolve_tab_id(tab_id)
        await self.driver.click_semantic(
            resolved_tab_id,
            role=role,
            name=name,
            text=text,
            label=label,
        )
        if check_challenges:
            await self._check_and_handoff(resolved_tab_id)

    async def fill_semantic(
        self,
        value: str,
        *,
        tab_id: str | None = None,
        label: str | None = None,
        placeholder: str | None = None,
        role: str | None = None,
        name: str | None = None,
        selector_hint: str | None = None,
        check_challenges: bool = False,
    ) -> None:
        resolved_tab_id = await self._resolve_tab_id(tab_id)
        await self.driver.fill_semantic(
            resolved_tab_id,
            value,
            label=label,
            placeholder=placeholder,
            role=role,
            name=name,
            selector_hint=selector_hint,
        )
        if check_challenges:
            await self._check_and_handoff(resolved_tab_id)

    async def extract_page_summary(self, *, tab_id: str | None = None) -> PageSummary:
        resolved_tab_id = await self._resolve_tab_id(tab_id)
        summary = await self.driver.get_page_snapshot(resolved_tab_id)
        summary.detected_challenge = self.detector.detect(
            url=summary.url,
            title=summary.title,
            dom_markers=summary.dom_markers,
            html_snippet=summary.text_excerpt,
        )
        return summary

    async def _check_and_handoff(self, tab_id: str) -> HandoffRequest | None:
        summary = await self.extract_page_summary(tab_id=tab_id)
        if summary.detected_challenge is None or not self.auto_handoff:
            return None

        request = await self.handoff_engine.request_handoff(
            task_id=self.task_id,
            tab_id=tab_id,
            url=summary.url,
            reason=summary.detected_challenge,
        )
        if request.state != "completed" and self.raise_on_incomplete_handoff:
            raise HandoffIncompleteError(request)
        return request

    async def _resolve_tab_id(self, tab_id: str | None) -> str:
        if tab_id is not None:
            return tab_id
        active = await self.get_active_tab()
        if active is None:
            created = await self.driver.open_tab("about:blank")
            return created.tab_id
        return active.tab_id
