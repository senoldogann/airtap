"""Direct Chrome DevTools Protocol (CDP) Lane — pooled HTTP discovery & URL verification."""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx
import websockets

logger = logging.getLogger("airtap.cdp")

CDP_DISCOVERY_URL = "http://127.0.0.1:9222/json/list"

_cdp_client: httpx.AsyncClient | None = None


def _get_cdp_client() -> httpx.AsyncClient:
    global _cdp_client
    if _cdp_client is None or _cdp_client.is_closed:
        _cdp_client = httpx.AsyncClient(
            timeout=0.18,
            limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=60.0),
        )
    return _cdp_client


async def close_cdp_client() -> None:
    global _cdp_client
    if _cdp_client and not _cdp_client.is_closed:
        await _cdp_client.aclose()
        _cdp_client = None


async def get_active_chrome_tab() -> dict[str, Any] | None:
    """Return active page target metadata (title, url, webSocketDebuggerUrl) if CDP is open."""
    try:
        client = _get_cdp_client()
        resp = await client.get(CDP_DISCOVERY_URL)
        if resp.status_code != 200:
            return None
        targets = resp.json()
        for t in targets:
            if t.get("type") == "page" and t.get("webSocketDebuggerUrl") and not str(t.get("url", "")).startswith("devtools://"):
                return t
    except Exception as exc:
        logger.debug("CDP discovery inactive: %s", exc)
        return None
    return None


async def get_chrome_active_url() -> str | None:
    tab = await get_active_chrome_tab()
    return str(tab.get("url")) if tab and tab.get("url") else None


async def cdp_eval(js_expr: str) -> Any:
    tab = await get_active_chrome_tab()
    if not tab or not tab.get("webSocketDebuggerUrl"):
        return None
    try:
        async with websockets.connect(tab["webSocketDebuggerUrl"], open_timeout=0.5, close_timeout=0.5) as ws:
            await ws.send(
                json.dumps(
                    {
                        "id": 1,
                        "method": "Runtime.evaluate",
                        "params": {"expression": js_expr, "returnByValue": True},
                    }
                )
            )
            raw = await ws.recv()
            msg = json.loads(raw)
            return msg.get("result", {}).get("result", {}).get("value")
    except Exception as exc:
        logger.debug("CDP eval failed: %s", exc)
        return None
