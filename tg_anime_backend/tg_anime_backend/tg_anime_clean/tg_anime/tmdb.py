"""TMDB poster lookup (optional, v1 stub).

Enabled by ``tmdb.enabled`` in config. v1 only exposes a single function; if
Emby's built-in scrapers are sufficient you never need to call this.
"""
from __future__ import annotations

import logging

import httpx

log = logging.getLogger(__name__)

_BASE = "https://api.themoviedb.org/3"


async def search_poster(
    title: str,
    api_key: str,
    *,
    language: str = "zh-CN",
    timeout: float = 5.0,
) -> tuple[int | None, str | None]:
    """Return ``(tmdb_id, poster_url)`` for the first TV match, or ``(None, None)``."""
    if not api_key:
        return None, None
    params = {"query": title, "api_key": api_key, "language": language}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.get(f"{_BASE}/search/tv", params=params)
            r.raise_for_status()
            data = r.json()
    except Exception as exc:  # noqa: BLE001
        log.warning("TMDB search failed for %r: %s", title, exc)
        return None, None

    results = data.get("results") or []
    if not results:
        return None, None
    first = results[0]
    tmdb_id = first.get("id")
    poster_path = first.get("poster_path")
    poster_url = (
        f"https://image.tmdb.org/t/p/original{poster_path}" if poster_path else None
    )
    return tmdb_id, poster_url


__all__ = ["search_poster"]
