"""Screen streaming + hardened macOS Accessibility Tree perception + Touch-to-Point resolver."""

# pyright: reportAttributeAccessIssue=false, reportMissingImports=false
# Reason: pyobjc (Quartz, ApplicationServices, AppKit) ships no type stubs, so every
# attribute of those modules is unknown to the checker, and it is macOS-only, so the Linux CI
# gate checks this file without it installed. Only this file's lazy imports use them.

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import io
import logging
import platform
import re
import threading
import time
from typing import TYPE_CHECKING, Any

from PIL import Image, ImageDraw

from airtap.models import AXNode, DesktopSnapshot, TouchPoint
from airtap.os.fingerprint import make_ax_fingerprint

if TYPE_CHECKING:
    from airtap.os.native_bridge import NativeDaemonClient

logger = logging.getLogger("airtap.perception")

INTERACTIVE_ROLES = {
    "AXButton",
    "AXTextField",
    "AXTextArea",
    "AXSearchField",
    "AXSecureTextField",
    "AXLink",
    "AXMenuItem",
    "AXMenuButton",
    "AXCheckBox",
    "AXRadioButton",
    "AXPopUpButton",
    "AXComboBox",
    "AXTab",
    "AXSlider",
    "AXRow",
    "AXCell",
}

_CONTAINER_ROLES = {"AXRow", "AXCell", "AXScrollArea", "AXGroup"}
# Text-only roles: not listed as elements, but their text feeds the content hash so a step that only
# changes page text (search results, a reply, a counter) still counts as a UI change.
_CONTENT_ROLES = {"AXStaticText", "AXHeading"}


def content_hash(texts: list[str]) -> str:
    """Digest of the visible text, the same as the daemon's ``content_hash``."""
    return hashlib.sha256("\x1f".join(texts).encode("utf-8")).hexdigest()[:12]


def build_ax_hash(front_app: str, window_title: str, elements: list[AXNode], content_digest: str) -> str:
    """Hash of the UI state: front app, window, listed elements and the visible text."""
    hash_src = f"{front_app}|{window_title}|{content_digest}|" + "|".join(f"{e.fingerprint}:{e.value}" for e in elements)
    return hashlib.sha1(hash_src.encode("utf-8")).hexdigest()[:12]


_SECRET_VALUE_RE = re.compile(r"(AIza[0-9A-Za-z\-_]{20,}|sk-[A-Za-z0-9\-_]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9\-_.]{16,})")

_thread_local = threading.local()


def _redact_value(role: str, val: str | None) -> str | None:
    if role == "AXSecureTextField":
        return "[REDACTED_SECRET]"
    if not val:
        return val
    if _SECRET_VALUE_RE.search(val):
        return "[REDACTED_SECRET]"
    return val[:60]


def get_logical_screen_size() -> tuple[int, int]:
    """Return macOS logical point dimensions (matches Quartz CGEvent & AX coordinate space)."""
    if platform.system() == "Darwin":
        try:
            import Quartz

            bounds = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
            w, h = int(bounds.size.width), int(bounds.size.height)
            if w > 0 and h > 0:
                return w, h
        except Exception as exc:
            logger.debug("CGDisplayBounds fallback triggered: %s", exc)
    return 1440, 900


def check_macos_permissions() -> dict[str, bool]:
    """Check Screen Recording and Accessibility permissions safely on macOS."""
    if platform.system() != "Darwin":
        return {"screen_recording": True, "accessibility": True}

    screen_ok = False
    ax_ok = False
    try:
        import Quartz

        if hasattr(Quartz, "CGPreflightScreenCaptureAccess"):
            screen_ok = bool(Quartz.CGPreflightScreenCaptureAccess())
        else:
            screen_ok = True
    except Exception:
        screen_ok = False

    try:
        import ApplicationServices

        if hasattr(ApplicationServices, "AXIsProcessTrusted"):
            ax_ok = bool(ApplicationServices.AXIsProcessTrusted())
    except Exception:
        ax_ok = False

    return {"screen_recording": screen_ok, "accessibility": ax_ok}


class ScreenCapture:
    """Adaptive screen capture with logical macOS dimensions, zero-copy cache, and diff-skipping."""

    def __init__(self, max_width: int = 1280, quality: int = 62, demo_mode: bool = False):
        self.max_width = max_width
        self.quality = quality
        self.demo_mode = demo_mode
        self._last_hash: str = ""
        self._logical_size: tuple[int, int] = (1440, 900) if demo_mode else get_logical_screen_size()
        self._frame_counter = 0
        self._latest_frame_bytes: bytes | None = None
        self._latest_frame_mime: str = "image/jpeg"
        self._latest_frame_ts: float = 0.0

    @property
    def screen_size(self) -> tuple[int, int]:
        return self._logical_size

    def update_latest_frame(self, frame_bytes: bytes, mime: str = "image/jpeg") -> None:
        self._latest_frame_bytes = frame_bytes
        self._latest_frame_mime = mime
        self._latest_frame_ts = time.monotonic()

    def refresh_frame_timestamp(self) -> None:
        """Keep idle stream frames valid when ScreenCaptureKit skips unchanged dirtyRects."""
        if self._latest_frame_bytes is not None:
            self._latest_frame_ts = time.monotonic()

    def get_latest_frame_raw(self) -> bytes | None:
        return self._latest_frame_bytes

    def get_cached_frame_b64(self, max_age_s: float = 15.0) -> tuple[str, str] | None:
        if self._latest_frame_bytes and (time.monotonic() - self._latest_frame_ts) <= max_age_s:
            return base64.b64encode(self._latest_frame_bytes).decode("ascii"), self._latest_frame_mime
        return None

    def _get_mss(self) -> Any:
        sct = getattr(_thread_local, "mss_instance", None)
        if sct is None:
            import mss

            sct = mss.mss()
            _thread_local.mss_instance = sct
        return sct

    def _render_demo_frame(self, overlay_text: str = "") -> Image.Image:
        self._frame_counter += 1
        w, h = 1280, 720
        img = Image.new("RGB", (w, h), (15, 17, 23))
        draw = ImageDraw.Draw(img)

        draw.rectangle([0, 0, w, 30], fill=(24, 27, 36))
        draw.text((18, 8), "Airtap Demo Desktop   File   Edit   View   Window", fill=(215, 222, 235))
        draw.text((w - 175, 8), f"Live Frame #{self._frame_counter:04d}", fill=(140, 155, 180))

        draw.rounded_rectangle([90, 74, w - 90, h - 68], radius=16, fill=(22, 25, 34), outline=(52, 60, 78), width=2)
        for idx, col in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
            cx = 118 + idx * 20
            draw.ellipse([cx - 6, 94 - 6, cx + 6, 94 + 6], fill=col)
        draw.rounded_rectangle([240, 82, w - 240, 108], radius=8, fill=(32, 37, 49))
        draw.text((260, 89), "https://github.com/airtap/demo/pull/42", fill=(168, 180, 204))

        draw.text((130, 145), "Pull Request #42: Sub-Second Phone-to-Desktop Agent", fill=(242, 246, 252))
        draw.text((130, 174), "Tap anywhere on your phone screen or speak a command to test Touch-to-Point.", fill=(145, 158, 182))

        draw.rounded_rectangle([130, 230, 420, 278], radius=10, fill=(34, 41, 56), outline=(74, 88, 118), width=1)
        draw.text((150, 247), "[#1] Search repository...", fill=(150, 165, 190))

        draw.rounded_rectangle([130, 310, 720, 440], radius=12, fill=(28, 33, 45), outline=(66, 78, 104), width=1)
        draw.text((150, 328), "[#2] Write a review comment...", fill=(150, 165, 190))

        draw.rounded_rectangle([130, 468, 290, 514], radius=10, fill=(16, 185, 129))
        draw.text((168, 484), "[#3] Approve", fill=(9, 20, 16))

        draw.rounded_rectangle([310, 468, 480, 514], radius=10, fill=(59, 130, 246))
        draw.text((345, 484), "[#4] Comment", fill=(255, 255, 255))

        draw.rounded_rectangle([500, 468, 690, 514], radius=10, fill=(239, 68, 68))
        draw.text((532, 484), "[#5] Delete Branch", fill=(255, 255, 255))

        if overlay_text:
            draw.rounded_rectangle([130, 556, w - 130, 610], radius=10, fill=(31, 41, 55), outline=(59, 130, 246), width=1)
            draw.text((150, 576), overlay_text[:95], fill=(226, 236, 255))

        return img

    def _render_error_frame(self, message: str) -> Image.Image:
        w, h = 960, 540
        img = Image.new("RGB", (w, h), (12, 12, 16))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle([80, 160, w - 80, h - 160], radius=18, fill=(24, 18, 20), outline=(239, 68, 68), width=2)
        draw.text((120, 215), "Screen Capture Unavailable", fill=(255, 110, 100))
        draw.text((120, 255), message[:90], fill=(220, 224, 235))
        draw.text((120, 295), "System Settings -> Privacy & Security -> Screen Recording", fill=(150, 158, 175))
        return img

    def capture_image(self, overlay_text: str = "") -> Image.Image:
        if self.demo_mode:
            return self._render_demo_frame(overlay_text)

        self._logical_size = get_logical_screen_size()
        try:
            sct = self._get_mss()
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            raw = sct.grab(mon)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            if img.width > self.max_width:
                ratio = self.max_width / float(img.width)
                img = img.resize((self.max_width, int(img.height * ratio)), Image.Resampling.BILINEAR)
            return img
        except Exception as exc:
            logger.warning("mss capture error: %s", exc)
            return self._render_error_frame(f"Capture error: {exc.__class__.__name__}")

    def capture_frame_bytes(self, *, force: bool = False, overlay_text: str = "") -> tuple[bytes | None, str]:
        img = self.capture_image(overlay_text=overlay_text)

        thumb = img.resize((32, 18), Image.Resampling.NEAREST).tobytes()
        frame_hash = hashlib.md5(thumb).hexdigest()
        if not force and frame_hash == self._last_hash:
            self.refresh_frame_timestamp()
            return None, "image/webp"
        self._last_hash = frame_hash

        buf = io.BytesIO()
        try:
            img.save(buf, format="WEBP", quality=self.quality, method=0)
            raw_b = buf.getvalue()
            self.update_latest_frame(raw_b, "image/webp")
            return raw_b, "image/webp"
        except Exception:
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=self.quality)
            raw_b = buf.getvalue()
            self.update_latest_frame(raw_b, "image/jpeg")
            return raw_b, "image/jpeg"

    def capture_image_b64(self, max_width: int = 960) -> tuple[str, str]:
        cached = self.get_cached_frame_b64(max_age_s=15.0)
        if cached is not None:
            return cached
        img = self.capture_image()
        if img.width > max_width:
            ratio = max_width / float(img.width)
            img = img.resize((max_width, int(img.height * ratio)), Image.Resampling.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format="WEBP", quality=60, method=0)
        raw_b = buf.getvalue()
        self.update_latest_frame(raw_b, "image/webp")
        return base64.b64encode(raw_b).decode("ascii"), "image/webp"


class AXInspector:
    """Hardened macOS Accessibility Tree inspector backed by persistent Swift daemon when available."""

    # Visible controls kept per snapshot; prompts show a goal-ranked PROMPT_ELEMENTS of them.
    def __init__(self, demo_mode: bool = False, max_nodes: int = 150):
        self.demo_mode = demo_mode
        self.max_nodes = max_nodes
        self._ocr_cache_key: str = ""
        self._ocr_cache_ts: float = 0.0
        self._ocr_cache_nodes: list[AXNode] = []
        self._enhanced_pids: set[int] = set()

    def _focused_app_macos(self) -> tuple[str, str, Any | None, int]:
        try:
            import ApplicationServices as AS

            sys_el = AS.AXUIElementCreateSystemWide()
            AS.AXUIElementSetMessagingTimeout(sys_el, 0.15)
            err, app_el = AS.AXUIElementCopyAttributeValue(sys_el, "AXFocusedApplication", None)
            if err == 0 and app_el is not None:
                AS.AXUIElementSetMessagingTimeout(app_el, 0.15)
                err_t, title = AS.AXUIElementCopyAttributeValue(app_el, "AXTitle", None)
                name = str(title).strip() if (err_t == 0 and title) else ""
                pid = 0
                try:
                    _, pid = AS.AXUIElementGetPid(app_el, None)
                except Exception:
                    pid = 0
                bundle_id = ""
                try:
                    from AppKit import NSRunningApplication

                    if pid > 0:
                        r = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
                        if r is not None:
                            if not name:
                                name = str(r.localizedName() or "Unknown")
                            bundle_id = str(r.bundleIdentifier() or "")
                except Exception:
                    pass
                return (name or "Unknown"), bundle_id, app_el, int(pid)
        except Exception as exc:
            logger.warning("AX focused app lookup failed: %s", exc)

        try:
            from AppKit import NSWorkspace

            front = NSWorkspace.sharedWorkspace().frontmostApplication()
            if front is not None:
                pid = int(front.processIdentifier())
                import ApplicationServices as AS

                app_el = AS.AXUIElementCreateApplication(pid)
                AS.AXUIElementSetMessagingTimeout(app_el, 0.15)
                return str(front.localizedName() or "Unknown"), str(front.bundleIdentifier() or ""), app_el, pid
        except Exception as exc:
            logger.warning("NSWorkspace frontmost lookup failed: %s", exc)

        return "Unknown", "", None, 0

    def _collect_macos_ax(
        self, app_el: Any, app_name: str, bundle_id: str, pid: int, screen_size: tuple[int, int]
    ) -> tuple[str, list[AXNode], list[str]]:
        nodes: list[AXNode] = []
        texts: list[str] = []
        window_title = ""
        sw, sh = screen_size
        try:
            import ApplicationServices as AS

            if pid > 0 and pid not in self._enhanced_pids:
                self._enhanced_pids.add(pid)
                hay = f"{app_name} {bundle_id}".lower()
                if any(h in hay for h in ("chrome", "chromium", "electron", "code", "cursor", "arc", "brave")):
                    with contextlib.suppress(Exception):
                        AS.AXUIElementSetAttributeValue(app_el, "AXManualAccessibility", True)

            err, focused_win = AS.AXUIElementCopyAttributeValue(app_el, "AXFocusedWindow", None)
            if err != 0 or focused_win is None:
                return "", [], []
            AS.AXUIElementSetMessagingTimeout(focused_win, 0.15)

            err_t, title_val = AS.AXUIElementCopyAttributeValue(focused_win, "AXTitle", None)
            if err_t == 0 and title_val:
                window_title = str(title_val)

            queue: list[tuple[Any, int]] = [(focused_win, 0)]
            seen = 0
            deadline = time.perf_counter() + 0.16
            while queue and len(nodes) < self.max_nodes and seen < 320 and time.perf_counter() < deadline:
                el, depth = queue.pop(0)
                seen += 1
                if depth > 12:
                    continue

                err_r, role = AS.AXUIElementCopyAttributeValue(el, "AXRole", None)
                role_s = str(role) if err_r == 0 and role else ""

                if role_s in _CONTENT_ROLES:
                    _, text_val = AS.AXUIElementCopyAttributeValue(el, "AXValue", None)
                    if not text_val:
                        _, text_val = AS.AXUIElementCopyAttributeValue(el, "AXTitle", None)
                    if isinstance(text_val, str) and text_val:
                        texts.append(text_val[:200])

                if role_s in INTERACTIVE_ROLES:
                    _, title = AS.AXUIElementCopyAttributeValue(el, "AXTitle", None)
                    _, desc = AS.AXUIElementCopyAttributeValue(el, "AXDescription", None)
                    _, val = AS.AXUIElementCopyAttributeValue(el, "AXValue", None)
                    _, pos_val = AS.AXUIElementCopyAttributeValue(el, "AXPosition", None)
                    _, size_val = AS.AXUIElementCopyAttributeValue(el, "AXSize", None)

                    t_s = str(title or "").strip()
                    d_s = str(desc or "").strip()
                    label = t_s if t_s else d_s
                    raw_val = str(val).strip() if isinstance(val, (str, int, float)) else None
                    safe_val = _redact_value(role_s, raw_val)

                    x = y = w = h = 0
                    try:
                        if pos_val is not None:
                            ok_p, pt = AS.AXValueGetValue(pos_val, AS.kAXValueCGPointType, None)
                            if ok_p:
                                x, y = int(pt.x), int(pt.y)
                        if size_val is not None:
                            ok_s, sz = AS.AXValueGetValue(size_val, AS.kAXValueCGSizeType, None)
                            if ok_s:
                                w, h = int(sz.width), int(sz.height)
                    except Exception:
                        pass

                    if (
                        w > 4
                        and h > 4
                        and (label or safe_val or role_s in {"AXTextField", "AXTextArea", "AXSearchField", "AXSecureTextField"})
                    ):
                        clean_title = label or role_s.replace("AX", "")
                        nodes.append(
                            AXNode(
                                id=f"#{len(nodes) + 1}",
                                role=role_s,
                                title=clean_title,
                                value=safe_val,
                                x=x,
                                y=y,
                                w=w,
                                h=h,
                                fingerprint=make_ax_fingerprint(role_s, clean_title, x, y, sw, sh),
                                source="ax",
                            )
                        )

                err_c, children = AS.AXUIElementCopyAttributeValue(el, "AXChildren", None)
                if err_c == 0 and children:
                    for ch in list(children)[:45]:
                        queue.append((ch, depth + 1))
        except Exception as exc:
            logger.warning("macOS AX collection failed for '%s': %s", app_name, exc)
        return window_title, nodes, texts

    def _demo_elements(self) -> list[AXNode]:
        raw = [
            ("#1", "AXSearchField", "Search repository...", 146, 288, 326, 60),
            ("#2", "AXTextArea", "Write a review comment...", 146, 388, 664, 162),
            ("#3", "AXButton", "Approve", 146, 585, 180, 58),
            ("#4", "AXButton", "Comment", 349, 585, 191, 58),
            ("#5", "AXButton", "Delete Branch", 562, 585, 214, 58),
        ]
        return [
            AXNode(
                id=nid,
                role=role,
                title=title,
                x=x,
                y=y,
                w=w,
                h=h,
                fingerprint=make_ax_fingerprint(role, title, x, y, 1440, 900),
                source="ax",
            )
            for nid, role, title, x, y, w, h in raw
        ]

    def snapshot(
        self,
        screen_size: tuple[int, int] | None = None,
        include_webp_b64: str | None = None,
        *,
        allow_ocr: bool = False,
    ) -> DesktopSnapshot:
        t0 = time.perf_counter()
        sz = screen_size or ((1440, 900) if self.demo_mode else get_logical_screen_size())
        bundle_id = ""
        texts: list[str] = []
        if self.demo_mode or platform.system() != "Darwin":
            elements = self._demo_elements()
            front_app = "Google Chrome"
            bundle_id = "com.google.Chrome"
            window_title = "Pull Request #42 · airtap/demo"
        else:
            front_app, bundle_id, app_el, pid = self._focused_app_macos()
            window_title = ""
            elements = []
            if app_el is not None:
                window_title, elements, texts = self._collect_macos_ax(app_el, front_app, bundle_id, pid, sz)
            if allow_ocr and len(elements) < 5:
                cache_key = f"{front_app}|{window_title}"
                now = time.monotonic()
                if cache_key == self._ocr_cache_key and (now - self._ocr_cache_ts) < 2.0:
                    ocr_nodes = self._ocr_cache_nodes
                else:
                    from airtap.os.native_bridge import run_neural_ocr_sync

                    ocr_nodes = run_neural_ocr_sync(sz[0], sz[1], level="fast")
                    self._ocr_cache_key = cache_key
                    self._ocr_cache_ts = now
                    self._ocr_cache_nodes = ocr_nodes
                if ocr_nodes:
                    elements = elements + ocr_nodes[: max(0, self.max_nodes - len(elements))]

        ax_hash = build_ax_hash(front_app, window_title, elements, content_hash(texts))
        elapsed_ms = int((time.perf_counter() - t0) * 1000)

        return DesktopSnapshot(
            front_app=front_app,
            bundle_id=bundle_id,
            window_title=window_title,
            screen_w=sz[0],
            screen_h=sz[1],
            ax_hash=ax_hash,
            elements=elements,
            frame_webp_b64=include_webp_b64,
            captured_ms=elapsed_ms,
        )

    async def snapshot_async(
        self,
        screen_size: tuple[int, int] | None = None,
        *,
        daemon: NativeDaemonClient | None = None,
        allow_ocr: bool = False,
    ) -> DesktopSnapshot:
        """Sub-30ms async snapshot using persistent Swift daemon when available."""
        if not self.demo_mode and daemon is not None and platform.system() == "Darwin":
            t0 = time.perf_counter()
            res = await daemon.ax_tree(max_nodes=self.max_nodes)
            if res.get("ok"):
                sw = int(res.get("screen_w") or (screen_size[0] if screen_size else 1440))
                sh = int(res.get("screen_h") or (screen_size[1] if screen_size else 900))
                front_app = str(res.get("front_app") or "Unknown")
                bundle_id = str(res.get("bundle_id") or "")
                window_title = str(res.get("window_title") or "")
                elements = [
                    AXNode(
                        id=str(raw["id"]),
                        role=str(raw["role"]),
                        title=str(raw["title"]),
                        value=raw.get("value"),
                        x=int(raw["x"]),
                        y=int(raw["y"]),
                        w=int(raw["w"]),
                        h=int(raw["h"]),
                        fingerprint=make_ax_fingerprint(str(raw["role"]), str(raw["title"]), int(raw["x"]), int(raw["y"]), sw, sh),
                        source="ax",
                    )
                    for raw in res.get("elements", [])
                ]

                if allow_ocr and len(elements) < 5:
                    cache_key = f"{front_app}|{window_title}"
                    now = time.monotonic()
                    if cache_key == self._ocr_cache_key and (now - self._ocr_cache_ts) < 2.0:
                        ocr_nodes = self._ocr_cache_nodes
                    else:
                        from airtap.os.native_bridge import _ocr_dicts_to_nodes

                        ocr_res = await daemon.ocr(level="fast")
                        ocr_nodes = _ocr_dicts_to_nodes(ocr_res.get("elements", []), sw, sh) if ocr_res.get("ok") else []
                        self._ocr_cache_key = cache_key
                        self._ocr_cache_ts = now
                        self._ocr_cache_nodes = ocr_nodes
                    if ocr_nodes:
                        elements = elements + ocr_nodes[: max(0, self.max_nodes - len(elements))]

                cb_raw = res.get("canvas_bounds")
                canvas_bounds = (
                    {
                        "x": int(cb_raw["x"]),
                        "y": int(cb_raw["y"]),
                        "w": int(cb_raw["w"]),
                        "h": int(cb_raw["h"]),
                    }
                    if isinstance(cb_raw, dict) and all(k in cb_raw for k in ("x", "y", "w", "h"))
                    else None
                )

                return DesktopSnapshot(
                    front_app=front_app,
                    bundle_id=bundle_id,
                    window_title=window_title,
                    screen_w=sw,
                    screen_h=sh,
                    ax_hash=build_ax_hash(front_app, window_title, elements, str(res.get("content_hash") or "")),
                    elements=elements,
                    canvas_bounds=canvas_bounds,
                    captured_ms=int((time.perf_counter() - t0) * 1000),
                )

        return await asyncio.to_thread(self.snapshot, screen_size, None, allow_ocr=allow_ocr)

    def element_at(self, sx: int, sy: int, snap: DesktopSnapshot) -> AXNode | None:
        """Find deepest/smallest-area AX element containing (sx, sy), preferring leaf controls over rows/cells."""
        containing: list[AXNode] = []
        for el in snap.elements:
            if el.x <= sx <= (el.x + el.w) and el.y <= sy <= (el.y + el.h):
                containing.append(el)

        if containing:
            containing.sort(key=lambda e: (1 if e.role in _CONTAINER_ROLES else 0, max(1, e.w) * max(1, e.h)))
            return containing[0]

        if snap.elements:
            best_dist = 24 * 24  # Tight 24pt tolerance — never misfire 79pt away on empty taps
            best: AXNode | None = None
            for el in snap.elements:
                d2 = (el.cx - sx) ** 2 + (el.cy - sy) ** 2
                if d2 < best_dist:
                    best_dist = d2
                    best = el
            return best
        return None

    def resolve_touch(
        self,
        x_norm: float,
        y_norm: float,
        snap: DesktopSnapshot,
        bbox_norm: list[float] | None = None,
    ) -> TouchPoint:
        x_c = min(1.0, max(0.0, x_norm))
        y_c = min(1.0, max(0.0, y_norm))
        sx = int(round(x_c * snap.screen_w))
        sy = int(round(y_c * snap.screen_h))
        hit = self.element_at(sx, sy, snap)

        return TouchPoint(
            x_norm=x_c,
            y_norm=y_c,
            bbox_norm=bbox_norm,
            screen_x=sx,
            screen_y=sy,
            resolved_ax_id=hit.id if hit else None,
            resolved_label=hit.title if hit else None,
        )

    async def resolve_touch_async(
        self,
        x_norm: float,
        y_norm: float,
        screen_size: tuple[int, int],
        *,
        daemon: NativeDaemonClient | None = None,
        bbox_norm: list[float] | None = None,
    ) -> TouchPoint:
        """Fast ~2ms hit-test via persistent Swift daemon when live; snapshot fallback otherwise."""
        x_c = min(1.0, max(0.0, x_norm))
        y_c = min(1.0, max(0.0, y_norm))
        sx = int(round(x_c * screen_size[0]))
        sy = int(round(y_c * screen_size[1]))

        if not self.demo_mode and daemon is not None and platform.system() == "Darwin":
            res = await daemon.hit_test(sx, sy)
            if res.get("ok") and res.get("found"):
                title = str(res.get("title") or "").strip()
                role = str(res.get("role") or "")
                return TouchPoint(
                    x_norm=x_c,
                    y_norm=y_c,
                    bbox_norm=bbox_norm,
                    screen_x=sx,
                    screen_y=sy,
                    resolved_ax_id=None,
                    resolved_label=title or (role.replace("AX", "") if role else None),
                )

        snap = await self.snapshot_async(screen_size, daemon=daemon, allow_ocr=False)
        return self.resolve_touch(x_c, y_c, snap, bbox_norm=bbox_norm)
