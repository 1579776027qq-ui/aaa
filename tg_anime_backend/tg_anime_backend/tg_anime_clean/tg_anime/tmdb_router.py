"""FastAPI routes that turn the tg_anime proxy into a single entrypoint
for the Android client.

Three families of endpoints:

    GET /api/tmdb/list?endpoint=popular|trending|top_rated|now_playing|upcoming
                      &kind=movie|tv|all
                      &page=N&window=day|week&lang=zh-CN&region=
        TMDB list pass-through, normalised to {results:[{id, kind, title,
        poster, backdrop, overview, rating, year}], page, total_pages,
        total_results}. ``poster`` / ``backdrop`` are already full
        image.tmdb.org URLs — the client rewrites them to /api/img on
        display so the entire stream goes via this proxy.

    GET /api/bgm/{path:path}
        Pass-through to https://api.bgm.tv/{path} with proper Referer/UA.
        Lets the Android client hit Bangumi without owning the TLS leg.

    GET /api/img?u=<urlencoded url>
        Image proxy. Allowlist: image.tmdb.org, lain.bgm.tv,
        bangumi-image.bangumi.tv. Streams bytes and tacks on a long
        Cache-Control so the client (and any CDN in between) can cache.

Auth
----
None — these endpoints are read-only and the rest of the tg_anime proxy
is already unauthenticated. If you expose this to the public internet,
put a reverse proxy with auth in front.

Config
------
TMDB Bearer is resolved in this order (first non-empty wins):

    1. env TMDB_BEARER
    2. cfg.tmdb.bearer
    3. cfg.tmdb.api_key   (legacy field reused if it holds a v4 read token)

If none is set, /api/tmdb/list returns 503.
"""
from __future__ import annotations

import logging
import os
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .config import load_config

log = logging.getLogger(__name__)
router = APIRouter()

_TMDB_BASE = "https://api.themoviedb.org/3"
_TMDB_IMG_BASE = "https://image.tmdb.org/t/p"
_BGM_BASE = "https://api.bgm.tv"

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

# Hosts that /api/img is allowed to fetch from. Keep this tight — it's an
# open proxy otherwise.
_IMG_ALLOWLIST = frozenset({
    "image.tmdb.org",
    "lain.bgm.tv",
    "bangumi-image.bangumi.tv",
})

# Cache image responses for 30 days. TMDB / bgm image paths are content-
# addressed so this is safe.
_IMG_CACHE_HEADER = "public, max-age=2592000, immutable"


# --------------------------------------------------------------------- TMDB

def _tmdb_bearer() -> str:
    """Resolve the TMDB v4 read token. Empty string if not configured."""
    env = (os.environ.get("TMDB_BEARER") or "").strip()
    if env:
        return env
    try:
        cfg = load_config()
    except FileNotFoundError:
        return ""
    tmdb = getattr(cfg, "tmdb", None)
    if not tmdb:
        return ""
    return (
        (getattr(tmdb, "bearer", None) or "").strip()
        or (getattr(tmdb, "api_key", None) or "").strip()
    )


def _img_url(path: str | None, size: str = "w500") -> str | None:
    if not path:
        return None
    if path.startswith("http://") or path.startswith("https://"):
        return path
    return f"{_TMDB_IMG_BASE}/{size}{path}"


def _normalize_list_item(r: dict, fallback_kind: str = "movie") -> dict:
    kind = r.get("media_type") or fallback_kind
    title = r.get("title") or r.get("name") or ""
    date = r.get("release_date") or r.get("first_air_date") or ""
    return {
        "id": r.get("id"),
        "kind": kind,
        "title": title,
        "original_title": r.get("original_title") or r.get("original_name") or "",
        "poster": _img_url(r.get("poster_path"), "w500"),
        "backdrop": _img_url(r.get("backdrop_path"), "w1280"),
        "overview": r.get("overview") or "",
        "rating": r.get("vote_average"),
        "year": (date or "")[:4],
    }


def _tmdb_path(endpoint: str, kind: str, window: str) -> tuple[str, str]:
    """Return (tmdb path, normalised kind). Raises ValueError on bad input."""
    endpoint = (endpoint or "popular").lower()
    kind = (kind or "movie").lower()
    if endpoint == "trending":
        if kind not in ("movie", "tv", "all"):
            kind = "movie"
        win = window if window in ("day", "week") else "week"
        return f"/trending/{kind}/{win}", kind
    if endpoint in ("popular", "top_rated"):
        if kind not in ("movie", "tv"):
            kind = "movie"
        return f"/{kind}/{endpoint}", kind
    if endpoint in ("now_playing", "upcoming"):
        # TMDB only exposes these for movie.
        return f"/movie/{endpoint}", "movie"
    raise ValueError(f"unknown TMDB endpoint: {endpoint}")


@router.get("/api/tmdb/list")
async def tmdb_list(
    endpoint: str = Query(default="popular"),
    kind: str = Query(default="movie"),
    page: int = Query(default=1, ge=1, le=500),
    window: str = Query(default="week"),
    lang: str = Query(default="zh-CN"),
    region: str = Query(default=""),
) -> JSONResponse:
    """TMDB list pass-through. See module docstring for params."""
    bearer = _tmdb_bearer()
    if not bearer:
        raise HTTPException(
            503,
            "TMDB bearer not configured. Set env TMDB_BEARER or "
            "cfg.tmdb.bearer in config.yaml.",
        )
    try:
        path, kind_norm = _tmdb_path(endpoint, kind, window)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    params: dict[str, Any] = {"language": lang, "page": page}
    if region:
        params["region"] = region

    headers = {
        "Authorization": f"Bearer {bearer}",
        "Accept": "application/json",
        "User-Agent": _BROWSER_UA,
    }

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.get(f"{_TMDB_BASE}{path}", params=params, headers=headers)
    except httpx.HTTPError as exc:
        log.warning("tmdb list upstream error: %s", exc)
        raise HTTPException(502, f"TMDB upstream error: {exc}") from exc

    if r.status_code >= 400:
        log.warning("tmdb list %s%s -> %s: %s", path, params, r.status_code, r.text[:200])
        raise HTTPException(r.status_code, f"TMDB upstream {r.status_code}")

    data = r.json()
    raw = data.get("results") or []
    results = [
        _normalize_list_item(
            row,
            fallback_kind=kind_norm if kind_norm != "all" else "movie",
        )
        for row in raw
    ]
    return JSONResponse({
        "results": results,
        "page": data.get("page") or page,
        "total_pages": data.get("total_pages") or 1,
        "total_results": data.get("total_results") or len(results),
    })


# --------------------------------------------------------------------- bgm.tv

@router.get("/api/bgm/{path:path}")
async def bgm_proxy(path: str, request: Request) -> JSONResponse:
    """Pass-through to api.bgm.tv with a real Referer / UA.

    Forwards query string as-is. Anything that returns non-JSON
    (i.e. errors) is wrapped into the response so the client doesn't
    blow up on a content-type mismatch.
    """
    # Strip leading slashes defensively — FastAPI's {path:path} preserves
    # them.
    rel = path.lstrip("/")
    upstream = f"{_BGM_BASE}/{rel}"
    headers = {
        "User-Agent": _BROWSER_UA,
        "Referer": "https://bgm.tv/",
        "Accept": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
            r = await client.get(
                upstream,
                params=dict(request.query_params),
                headers=headers,
            )
    except httpx.HTTPError as exc:
        log.warning("bgm proxy upstream error %s: %s", upstream, exc)
        raise HTTPException(502, f"bgm upstream error: {exc}") from exc

    # bgm.tv returns JSON for /v0/* and HTML for some legacy paths. We pass
    # JSON through, and surface non-JSON as a 502 to keep the client simple.
    ctype = r.headers.get("content-type", "")
    if "application/json" in ctype:
        try:
            return JSONResponse(r.json(), status_code=r.status_code)
        except ValueError:
            pass
    log.warning("bgm proxy non-json (%s) ctype=%s", r.status_code, ctype)
    raise HTTPException(r.status_code or 502, f"bgm non-JSON ({ctype or 'unknown'})")


# --------------------------------------------------------------------- /api/img

def _allowed_img(u: str) -> bool:
    try:
        p = urlparse(u)
    except ValueError:
        return False
    if p.scheme not in ("http", "https"):
        return False
    return (p.hostname or "").lower() in _IMG_ALLOWLIST


@router.get("/api/img")
async def img_proxy(u: str = Query(..., description="absolute image URL")) -> StreamingResponse:
    """Image proxy with an explicit host allowlist.

    Streams the upstream bytes verbatim. Adds a 30-day Cache-Control so
    Coil (and any HTTP cache in between) can keep these around.
    """
    if not _allowed_img(u):
        raise HTTPException(400, "host not in allowlist")

    p = urlparse(u)
    headers = {"User-Agent": _BROWSER_UA, "Accept": "image/*,*/*;q=0.8"}
    if (p.hostname or "").endswith("bgm.tv"):
        headers["Referer"] = "https://bgm.tv/"
    elif (p.hostname or "") == "image.tmdb.org":
        headers["Referer"] = "https://www.themoviedb.org/"

    # We use a manual httpx stream so the response body is forwarded byte-
    # for-byte without buffering the whole image into memory.
    client = httpx.AsyncClient(timeout=15.0, follow_redirects=True)
    try:
        upstream = await client.send(
            client.build_request("GET", u, headers=headers),
            stream=True,
        )
    except httpx.HTTPError as exc:
        await client.aclose()
        log.warning("img proxy upstream error %s: %s", u, exc)
        raise HTTPException(502, f"img upstream error: {exc}") from exc

    if upstream.status_code >= 400:
        body = await upstream.aread()
        await upstream.aclose()
        await client.aclose()
        log.warning("img proxy %s -> %s: %s", u, upstream.status_code, body[:200])
        raise HTTPException(upstream.status_code, f"img upstream {upstream.status_code}")

    media_type = upstream.headers.get("content-type", "application/octet-stream")

    async def _iter():
        try:
            async for chunk in upstream.aiter_raw(chunk_size=64 * 1024):
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    resp_headers = {"Cache-Control": _IMG_CACHE_HEADER}
    cl = upstream.headers.get("content-length")
    if cl:
        resp_headers["Content-Length"] = cl
    etag = upstream.headers.get("etag")
    if etag:
        resp_headers["ETag"] = etag

    return StreamingResponse(_iter(), media_type=media_type, headers=resp_headers)


# --------------------------------------------------------------------- acgn.es

from opencc import OpenCC

_t2s = OpenCC("t2s")
_s2t = OpenCC("s2t")


def _variants(word: str) -> list[str]:
    """Return deduplicated list of simplified + traditional variants."""
    simp = _t2s.convert(word)
    trad = _s2t.convert(word)
    seen: dict[str, None] = {}
    for v in (word, simp, trad):
        v = v.strip()
        if v and v not in seen:
            seen[v] = None
    return list(seen)


@router.get("/proxy/acgn")
async def proxy_acgn(
    word: str = "",
    page: int = 0,
    limit: int = 24,
    cid: int = 0,
    sort: str = "time",
    file_suffix: str = "",
) -> JSONResponse:
    """Search acgn.es with both simplified and traditional variants, merge results."""
    variants = _variants(word)
    if not variants:
        return JSONResponse({"code": 0, "data": []})

    base_params: dict[str, Any] = {"page": page, "limit": limit, "cid": cid, "sort": sort}
    if file_suffix:
        base_params["file_suffix"] = file_suffix

    headers = {"Referer": "https://search.acgn.es/", "User-Agent": _BROWSER_UA}

    async def _fetch_one(client: httpx.AsyncClient, w: str) -> list[dict]:
        params = {**base_params, "word": w}
        try:
            r = await client.get(
                "https://search.acgn.es/api/",
                params=params,
                headers=headers,
            )
            if r.status_code == 200:
                data = r.json()
                if data.get("code") == 0:
                    return data.get("data", [])
        except httpx.HTTPError as exc:
            log.warning("acgn proxy variant=%r error: %s", w, exc)
        return []

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            import asyncio
            results_lists = await asyncio.gather(*(_fetch_one(client, v) for v in variants))
    except httpx.HTTPError as exc:
        log.warning("acgn proxy upstream error: %s", exc)
        raise HTTPException(502, f"acgn upstream error: {exc}") from exc

    # Merge + deduplicate by (channel_id, msg_id)
    seen: set[tuple[int, int]] = set()
    merged: list[dict] = []
    for lst in results_lists:
        for item in lst:
            key = (item.get("channel_id", 0), item.get("msg_id", 0))
            if key not in seen:
                seen.add(key)
                merged.append(item)

    return JSONResponse({"code": 0, "data": merged})


__all__ = ["router"]
