"""FastAPI routes for the TV/movie pipeline.

Endpoints
---------
GET  /tv/search?kw=<kw>            — bot-search via search.py, dedup'd
POST /tv/play     {"hit_id": N}    — transfer if needed, return playback URL
GET  /openlist/list?path=/quark    — browse OpenList file tree
GET  /openlist/url?path=/quark/... — resolve a file's streaming URL

All TV state lives in ``tv_db``. Cookies + admin password come from
``cfg.tv``.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import tv_db
from .config import load_config
from .openlist_client import OpenListClient
from .quark_client import QuarkClient, QuarkError
from .search import SearchSession, search_via_bot, start_search_session
from .tg_client import get_client

log = logging.getLogger(__name__)
router = APIRouter()

# These globals are initialised lazily by ``_get_clients`` so that the
# main process can fail loudly if config.tv is missing rather than at
# import time (which would break the existing /play and /by_link routes).
_quark: QuarkClient | None = None
_openlist: OpenListClient | None = None
_clients_lock = asyncio.Lock()


# Default "share landing" path inside OpenList. The user mounted Quark at
# ``/quark``; ``quark_client.save_share`` saves with ``to_pdir_fid="0"`` which
# is the user's Quark drive *root*, so newly-transferred shares land directly
# at ``/quark/<name>`` (not inside the virtual ``来自：分享`` folder).
DEFAULT_SHARE_DIR = "/quark"

# Plausible extensions for the "main" video file we point ExoPlayer at.
_VIDEO_EXTS = (
    ".mp4", ".mkv", ".mov", ".avi", ".ts", ".m4v",
    ".flv", ".wmv", ".webm", ".rmvb", ".m2ts",
)

# Strip pre-existing "字幕组|" and trailing markdown link garbage from titles.
_TITLE_BOT_PREFIX = re.compile(r"^[\[(【]?\s*[A-Za-z0-9_\-]{2,20}\s*[\])】]?\s*\|\s*")


# --------------------------------------------------------------------- clients

async def _get_clients() -> tuple[QuarkClient, OpenListClient]:
    """Build (and cache) the Quark + OpenList clients from config."""
    global _quark, _openlist
    async with _clients_lock:
        if _quark is not None and _openlist is not None:
            return _quark, _openlist

        cfg = load_config()
        tv = getattr(cfg, "tv", None)
        if not tv:
            raise HTTPException(
                500,
                "cfg.tv missing. Add a `tv:` section to config.yaml. "
                "See secrets.yaml.example.",
            )

        cookie = (getattr(tv, "quark_cookie", None) or "").strip()
        ol_url = getattr(tv, "openlist_url", None) or "http://127.0.0.1:5244"
        ol_user = getattr(tv, "openlist_user", None) or "admin"
        ol_pass = getattr(tv, "openlist_password", None) or ""
        if not cookie:
            raise HTTPException(500, "cfg.tv.quark_cookie is empty")
        if not ol_pass:
            raise HTTPException(500, "cfg.tv.openlist_password is empty")

        _quark = QuarkClient(cookie)
        _openlist = OpenListClient(ol_url, ol_user, ol_pass)
        return _quark, _openlist


# --------------------------------------------------------------------- helpers

def _clean_title(t: str) -> str:
    if not t:
        return ""
    t = _TITLE_BOT_PREFIX.sub("", t).strip()
    return t


def _is_video(name: str) -> bool:
    n = name.lower()
    return any(n.endswith(ext) for ext in _VIDEO_EXTS)


def _pick_main_file(entries: list[Any]) -> Any | None:
    """Heuristic: the biggest video file at this level is "the movie".

    For TV series this may be wrong (returns episode 01), but the App can
    list everything and let the user choose. We only need a default for
    the one-tap-and-play case.
    """
    videos = [e for e in entries if (not e.is_dir) and _is_video(e.name)]
    if not videos:
        return None
    return max(videos, key=lambda e: e.size)


# --------------------------------------------------------------------- /tv/search
#
# Pagination & cache model
# ------------------------
# Each unique ``kw`` is backed by a :class:`SearchSession` cached in memory
# for ``_CACHE_TTL`` seconds. The first request for a kw blocks until the
# first batch of ``_PAGE_SIZE`` hits is ready (or the search fully
# finishes). Subsequent requests with ``offset > 0`` (the frontend's
# "load more" button) read the *same* session, optionally waiting briefly
# for the bg drain to produce more hits.
#
# To force a fresh search (bypassing cache), pass ``?refresh=true``.

_PAGE_SIZE = 6
_CACHE_TTL = 300.0  # 5 minutes
_PAGINATION_WAIT_MAX = 5.0  # seconds: max we wait for bg drain when offset>0


@dataclass
class _SearchCacheEntry:
    session: SearchSession
    expires_at: float
    bot_username: str


_search_cache: dict[str, _SearchCacheEntry] = {}
_cache_lock = asyncio.Lock()


def _drop_session(kw: str) -> None:
    entry = _search_cache.pop(kw, None)
    if entry is None:
        return
    task = entry.session.bg_task
    try:
        if task is not None and not task.done():
            task.cancel()
    except Exception:
        log.exception("failed to cancel stale session for kw=%s", kw)


def _gc_expired_locked() -> None:
    """Drop expired cache entries. Caller must hold ``_cache_lock``."""
    now = time.monotonic()
    expired = [k for k, e in _search_cache.items() if e.expires_at <= now]
    for k in expired:
        _drop_session(k)


async def _get_or_start_session(kw: str, *, refresh: bool) -> tuple[SearchSession, str]:
    """Return a SearchSession for ``kw`` (cached if fresh, fresh otherwise).

    Holding ``_cache_lock`` across ``start_search_session`` ensures that
    concurrent requests for the same ``kw`` share a single session — no
    duplicate /s commands. Other ``kw`` requests aren't blocked because
    fastapi runs each request in its own task and ``_cache_lock`` is fine-
    grained (only held during cache mutation + initial start).
    """
    cfg = load_config()
    bot = getattr(getattr(cfg, "tv", None), "bot_username", None) or "Oscar4KBot"
    command = getattr(getattr(cfg, "tv", None), "bot_command", None) or "/s"
    settle = float(getattr(getattr(cfg, "tv", None), "bot_settle_sec", 5.0))

    async with _cache_lock:
        _gc_expired_locked()
        entry = _search_cache.get(kw)
        if entry is not None and not refresh:
            return entry.session, entry.bot_username

        # Refresh or miss → drop old (cancel any in-flight drain) and start anew.
        if entry is not None:
            _drop_session(kw)

        client = await get_client(cfg)
        try:
            session = await start_search_session(
                client, bot, kw,
                command=command,
                settle_time=settle,
                click_callback_buttons=True,
                max_clicks=20,
                first_batch_size=_PAGE_SIZE,
                max_total_hits=50,
            )
        except Exception as exc:
            log.exception("bot search failed for kw=%s", kw)
            raise HTTPException(502, f"bot search failed: {exc}") from exc

        _search_cache[kw] = _SearchCacheEntry(
            session=session,
            expires_at=time.monotonic() + _CACHE_TTL,
            bot_username=bot,
        )
        return session, bot


@router.get("/tv/search")
async def tv_search(
    kw: str,
    *,
    drive: str = "quark",
    offset: int = 0,
    page_size: int = _PAGE_SIZE,
    refresh: bool = False,
) -> dict:
    """Search Oscar4KBot for ``kw`` with cursor-based pagination.

    Query params
    ------------
    kw         : keyword (required)
    drive      : filter by network drive (default ``quark``; empty = all)
    offset     : starting index in the (filtered) hit list (default 0)
    page_size  : how many hits to return in this response (default 6)
    refresh    : if true, bypass cache and run a fresh bot search

    Response
    --------
    {
      keyword, offset, count, hits[],
      has_more     : true if more hits might still come (or are already cached)
      total_so_far : total filtered hits collected so far (includes earlier pages)
      drain_done   : true once the bg drain has finished
    }

    The frontend should *append* hits to its existing list (never replace) so
    that the user's scroll position is preserved.
    """
    kw = (kw or "").strip()
    if not kw:
        raise HTTPException(400, "kw is empty")
    if offset < 0:
        raise HTTPException(400, "offset must be >= 0")
    if page_size <= 0 or page_size > 50:
        raise HTTPException(400, "page_size must be in 1..50")

    session, bot = await _get_or_start_session(kw, refresh=refresh)

    def _filtered() -> list:
        snapshot = list(session.hits)
        return [h for h in snapshot if not drive or h.drive == drive]

    # If the caller wants a slice past what's currently collected and the bg
    # drain is still running, wait briefly for more hits to arrive.
    if offset > 0 and not session.is_done:
        deadline = time.monotonic() + _PAGINATION_WAIT_MAX
        while True:
            if len(_filtered()) > offset or session.is_done:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                await asyncio.wait_for(
                    session.drain_done.wait(),
                    timeout=min(0.4, remaining),
                )
            except asyncio.TimeoutError:
                pass

    filtered = _filtered()
    page = filtered[offset : offset + page_size]
    has_more = (offset + page_size) < len(filtered) or not session.is_done

    out = []
    for h in page:
        hit_id = tv_db.upsert_hit(
            keyword=kw,
            drive=h.drive,
            share_url=h.url,
            passcode=h.password or "",
            title=_clean_title(h.title),
            quality=list(h.quality or []),
            bot_source=h.source or f"bot:{bot}",
            posted_at=h.datetime or "",
        )
        out.append({
            "hit_id": hit_id,
            "drive": h.drive,
            "share_url": h.url,
            "passcode": h.password or "",
            "title": _clean_title(h.title),
            "quality": list(h.quality or []),
            "bot_source": h.source or f"bot:{bot}",
            "posted_at": h.datetime or "",
        })

    return {
        "keyword": kw,
        "offset": offset,
        "count": len(out),
        "hits": out,
        "has_more": has_more,
        "total_so_far": len(filtered),
        "drain_done": session.is_done,
    }


@router.get("/tv/search/cache_status")
async def tv_search_cache_status() -> dict:
    """Inspect the in-memory search cache (for debugging)."""
    now = time.monotonic()
    rows = []
    for kw, entry in _search_cache.items():
        rows.append({
            "keyword": kw,
            "hits_collected": len(entry.session.hits),
            "drain_done": entry.session.is_done,
            "expires_in_sec": max(0.0, entry.expires_at - now),
            "first_batch_ready": entry.session.first_batch_ready.is_set(),
        })
    return {"cache_ttl_sec": _CACHE_TTL, "entries": rows}


# --------------------------------------------------------------------- /tv/play

class TvPlayRequest(BaseModel):
    hit_id: int


@router.post("/tv/play")
async def tv_play(req: TvPlayRequest) -> dict:
    """Return a streaming URL for hit ``hit_id``, transferring if needed."""
    hit = tv_db.get_hit(req.hit_id)
    if hit is None:
        raise HTTPException(404, f"hit {req.hit_id} not found")
    if hit["drive"] != "quark":
        raise HTTPException(400, f"unsupported drive: {hit['drive']}")

    quark, openlist = await _get_clients()

    existing = tv_db.get_transfer_by_hit(req.hit_id)
    if existing and existing["main_file_path"]:
        # Already transferred; just resolve current streaming URL.
        try:
            url = await openlist.get_raw_url(existing["main_file_path"])
            tv_db.mark_played(int(existing["id"]))
            return {
                "url": url,
                "title": existing["main_file_path"].rsplit("/", 1)[-1],
                "cached": True,
                "folder": existing["openlist_dir"],
            }
        except Exception as exc:
            log.warning(
                "cached transfer no longer playable, will retransfer: %s", exc
            )

    # Transfer the share.
    log.info("transferring share %s for hit_id=%s", hit["share_url"], req.hit_id)
    try:
        result = await quark.transfer_share(hit["share_url"], hit["passcode"] or "")
    except QuarkError as exc:
        raise HTTPException(502, f"quark transfer failed: {exc}") from exc

    if not result.saved_names:
        raise HTTPException(502, "transfer succeeded but saved nothing")

    # Find the new folder/file in OpenList. ``saved_names`` is the list of
    # top-level entries (folders OR files) that landed under "来自：分享".
    # Force-refresh that directory so OpenList sees them.
    await openlist.refresh_path(DEFAULT_SHARE_DIR)

    new_name = result.saved_names[0]
    new_path = f"{DEFAULT_SHARE_DIR}/{new_name}"

    # If the share was a single file, ``new_path`` is the file path directly;
    # if it was a folder, we descend one level to pick the main video.
    main_file_path: str | None = None
    folder_for_record = DEFAULT_SHARE_DIR
    if _is_video(new_name):
        main_file_path = new_path
    else:
        # Treat as folder; list it (force refresh in case of timing race).
        try:
            entries = await openlist.list_path(new_path, refresh=True)
        except Exception as exc:
            raise HTTPException(
                502, f"openlist list failed for {new_path}: {exc}"
            ) from exc
        main = _pick_main_file(entries)
        if main:
            main_file_path = f"{new_path}/{main.name}"
            folder_for_record = new_path
        else:
            # No top-level video; descend one more level (e.g. some releases
            # nest in /4K REMUX/<files>/). Cheap: list first sub-folder.
            sub_dirs = [e for e in entries if e.is_dir]
            if sub_dirs:
                sub = sub_dirs[0]
                sub_path = f"{new_path}/{sub.name}"
                try:
                    sub_entries = await openlist.list_path(sub_path, refresh=True)
                except Exception:
                    sub_entries = []
                main = _pick_main_file(sub_entries)
                if main:
                    main_file_path = f"{sub_path}/{main.name}"
                    folder_for_record = sub_path

    if not main_file_path:
        raise HTTPException(
            502,
            f"transferred to {new_path} but found no video file; "
            "you may need to browse manually via /openlist/list",
        )

    transfer_id = tv_db.upsert_transfer(
        hit_id=req.hit_id,
        quark_folder_name=new_name,
        openlist_dir=folder_for_record,
        main_file_path=main_file_path,
        task_id=result.task_id,
        duration_sec=result.duration_sec,
    )

    url = await openlist.get_raw_url(main_file_path)
    tv_db.mark_played(transfer_id)
    return {
        "url": url,
        "title": main_file_path.rsplit("/", 1)[-1],
        "cached": False,
        "folder": folder_for_record,
        "transfer_sec": result.duration_sec,
    }


# --------------------------------------------------------------------- /openlist/*

@router.get("/openlist/list")
async def openlist_list(path: str = "/", *, refresh: bool = False) -> dict:
    """Direct passthrough — handy for the App's file-browser tab."""
    _, ol = await _get_clients()
    try:
        entries = await ol.list_path(path, refresh=refresh)
    except Exception as exc:
        raise HTTPException(502, f"openlist list failed: {exc}") from exc
    return {
        "path": path,
        "entries": [
            {
                "name": e.name,
                "size": e.size,
                "is_dir": e.is_dir,
                "modified": e.modified,
            }
            for e in entries
        ],
    }


@router.get("/openlist/url")
async def openlist_url(path: str) -> dict:
    """Resolve a file's playable streaming URL."""
    _, ol = await _get_clients()
    try:
        url = await ol.get_raw_url(path)
    except Exception as exc:
        raise HTTPException(502, f"openlist url failed: {exc}") from exc
    return {"path": path, "url": url}


__all__ = ["router"]
