"""Thin wrapper to trigger Emby library scans via HTTP API.

Optional — controlled by ``emby.enabled`` in config. If disabled we no-op so
indexer code can call ``trigger_scan`` unconditionally.
"""
from __future__ import annotations

import logging

import httpx

log = logging.getLogger(__name__)


async def trigger_scan(base_url: str, api_key: str, *, timeout: float = 5.0) -> bool:
    """POST ``/Library/Refresh`` on the Emby server. Returns success bool.

    Errors are swallowed (logged) — a missed scan is recoverable, Emby will
    scan again on its own schedule.
    """
    if not base_url or not api_key:
        log.warning("emby.trigger_scan called without url/api_key; skipping")
        return False
    url = base_url.rstrip("/") + "/Library/Refresh"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.post(url, headers={"X-Emby-Token": api_key})
            r.raise_for_status()
    except Exception as exc:  # noqa: BLE001 — best-effort
        log.warning("Emby scan trigger failed: %s", exc)
        return False
    log.info("Emby library refresh triggered (%s)", url)
    return True


__all__ = ["trigger_scan"]
