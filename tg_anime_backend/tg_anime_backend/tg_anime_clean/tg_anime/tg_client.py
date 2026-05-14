"""Telethon client singleton.

We deliberately do **not** support interactive login here — the spec assumes
the session file was created elsewhere (e.g. by ``search.py``). If the file
is missing or unauthorized we raise so the caller fails fast.
"""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from telethon import TelegramClient

log = logging.getLogger(__name__)

_client: TelegramClient | None = None
_lock = asyncio.Lock()


def _resolve_session_path(configured: str | os.PathLike[str]) -> Path:
    """Resolution order: $TG_SESSION → configured path → ./tg.session."""
    env = os.environ.get("TG_SESSION")
    candidates: list[Path] = []
    if env:
        candidates.append(Path(env))
    candidates.append(Path(configured))
    candidates.append(Path.cwd() / "tg.session")

    for c in candidates:
        # Telethon SQLiteSession appends ``.session`` if absent; either form
        # is acceptable on disk.
        if c.exists() or Path(str(c) + ".session").exists():
            return c
    # Return the configured path so the caller's error mentions it.
    return Path(configured)


async def get_client(cfg) -> TelegramClient:
    """Return the shared, connected, authorized :class:`TelegramClient`.

    Raises ``RuntimeError`` if the session file is missing or unauthorized —
    we never prompt for a phone number.
    """
    global _client
    async with _lock:
        if _client is not None and _client.is_connected():
            return _client

        session = _resolve_session_path(cfg.telethon.session_path)
        # If a literal ".session" suffix wasn't on disk yet, allow Telethon's
        # own SQLite layer to discover it, but still fail when neither variant
        # exists.
        if not session.exists() and not Path(str(session) + ".session").exists():
            raise RuntimeError(
                f"Session file missing: {session}. "
                "Login via search.py / Telethon first."
            )

        log.info("Connecting Telethon using session=%s", session)
        # Build proxy tuple if configured in config.yaml telethon.proxy
        proxy = None
        proxy_cfg = getattr(cfg.telethon, "proxy", None)
        if proxy_cfg:
            import socks
            ptype = getattr(proxy_cfg, "type", "socks5")
            scheme = socks.SOCKS5 if ptype == "socks5" else socks.HTTP
            proxy = (scheme, proxy_cfg.host, int(proxy_cfg.port))

        _client = TelegramClient(
            str(session),
            cfg.telethon.api_id,
            cfg.telethon.api_hash,
            device_model=getattr(cfg.telethon, "device_model", "Desktop"),
            system_version=getattr(cfg.telethon, "system_version", "Windows 10"),
            app_version=getattr(cfg.telethon, "app_version", "4.16.8 x64"),
            lang_code=getattr(cfg.telethon, "lang_code", "zh"),
            system_lang_code=getattr(cfg.telethon, "system_lang_code", "zh-CN"),
            proxy=proxy,
        )
        await _client.connect()
        if not await _client.is_user_authorized():
            await _client.disconnect()
            _client = None
            raise RuntimeError(
                "Session exists but is not authorized. Re-login via search.py."
            )
        return _client


async def disconnect() -> None:
    """Disconnect the singleton (used at process shutdown)."""
    global _client
    async with _lock:
        if _client is not None:
            try:
                await _client.disconnect()
            finally:
                _client = None


async def get_message(cfg, channel: str, msg_id: int):
    """Fetch a single message by ``(channel, msg_id)``; returns ``None`` if gone."""
    client = await get_client(cfg)
    return await client.get_messages(channel, ids=msg_id)


__all__ = ["get_client", "disconnect", "get_message"]
