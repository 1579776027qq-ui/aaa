"""FastAPI route for the anime-side (acgn.es) search.

Endpoint
--------
GET  /anime/search?word=<kw>&page=0&limit=240[&bgm=1][&deep=1]

Behaviour
~~~~~~~~~
1. Derive alias keywords from the user's word:
     - the raw word
     - Simplified ↔ Traditional Chinese conversions (zhconv)
     - canonical Japanese / Chinese names from bgm.tv search/subject
       (filtered with a 2-CJK-char overlap heuristic to avoid mis-hits)
2. Fan-out to search.acgn.es for every candidate keyword in parallel.
   Concurrency is capped (acgn.es returns "server busy" at higher rates);
   busy responses are retried with backoff.
3. Deduplicate hits by ``(channel_id, msg_id)``; the raw-word hits keep
   their order at the head of the list and the alias that *first* matched
   each hit is recorded on the hit.
4. Run every kept hit through :func:`parser.parse_filename` so the client
   does not need to ship its own regex set; the parsed episode / quality /
   group fields are inlined into each hit.

Long-show deep scrape (the "Conan problem")
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
acgn.es sorts by upload time, so for a long-running show like *Detective
Conan* the first ~240 hits are dominated by the most recently re-uploaded
episodes — typically EP1-60 (re-uploads) plus the latest EP1000+ batch,
with a giant hole over EP100-999 because those original messages are
years old and live many pages deep.

To fill the hole we run a **deep scrape** in the background whenever
the cached snapshot still has gaps:

* Triggered by ``?deep=1``, by an existing cache being marked partial,
  or by an "episode coverage" heuristic (max episode >= 200 OR coverage
  ratio < 70% of `[min..max]`).
* Walks acgn.es pages serially per keyword, ``DEEP_PAGE_SLEEP`` between
  pages, until ``DEEP_MAX_PAGES_PER_KW`` is reached or we hit
  ``DEEP_EMPTY_STREAK_STOP`` consecutive empty/busy pages.
* Each new chunk is **merge-stored** into the cache (no overwrite of
  earlier batches) so subsequent foreground requests see ever more
  episodes without restart.

Caching
~~~~~~~
- Every completed search is written to :mod:`anime_cache` (SQLite).
- Searches that return ≥500 hits get a 30-day TTL; everything else 1h.
- On a cache hit we return immediately. If the cached entry is stale,
  partial, or has gaps, a background task is fired to refresh it
  without blocking the current request.

Response shape::

    {
      "code": 0,
      "data": [...],                # list of hits (annotated)
      "total": 42,
      "keywords_used": [...],
      "partial": false,             # true if acgn.es throttled us
      "cached": false,
      "fresh": true,
      "age_seconds": 0,
      "deep_running": false,        # true if a background deep-scrape is filling
      "episode_coverage": {
          "min": 1, "max": 1108,
          "known_count": 87,
          "missing_ranges": [[61,89],[101,999]],
          "coverage_ratio": 0.078
      }
    }
"""
from __future__ import annotations

import asyncio
import logging
import time
import urllib.parse
from typing import Any

import httpx
import zhconv
from fastapi import APIRouter, HTTPException, Query

from . import anime_cache
from .parser import extract_quality, parse_filename

log = logging.getLogger(__name__)
router = APIRouter()

# Per-word locks so we never start more than one background refresh / deep
# scrape for the same query. Cleaned up after the task finishes.
_WORD_LOCKS: dict[str, asyncio.Lock] = {}
_LOCKS_GUARD = asyncio.Lock()

# Track in-flight deep scrapes for the response field "deep_running" and
# to suppress duplicate triggers within the same process.
_DEEP_RUNNING: set[str] = set()

# How long the foreground request is willing to wait for a cold scrape
# before giving the user whatever has been collected so far.
FOREGROUND_TIMEOUT_S = 8.0

ACGN_SEARCH_URL = "https://search.acgn.es/api/"
ACGN_PAGE_SIZE = 24
# acgn.es returns ``{"code":3,"msg":"server busy"}`` when we fan out too many
# parallel requests. Cap simultaneous in-flight requests.
ACGN_CONCURRENCY = 4

# Deep-scrape tunables.
# Per keyword, walk this many pages tops (24 * 200 = 4800 hits is enough
# for Conan today, with headroom).
DEEP_MAX_PAGES_PER_KW = 200
# Stop a keyword once we get this many consecutive empty/busy pages.
DEEP_EMPTY_STREAK_STOP = 3
# Sleep between pages so acgn.es doesn't 503 us. Empirically ~0.4s is OK.
DEEP_PAGE_SLEEP = 0.4
# Heuristic to decide whether an existing snapshot needs a deep scrape.
# Episodes are integers parsed from filenames, so coverage_ratio = known /
# (max - min + 1). Below this ratio we re-scrape.
DEEP_COVERAGE_THRESHOLD = 0.70
# Always deep-scrape once the show looks long (max episode >= this).
DEEP_TRIGGER_MAX_EPISODE = 200
# Cap the number of per-keyword deep tasks we run in parallel. acgn.es
# already returns busy at >4 concurrent requests, so this stays low.
DEEP_PARALLEL_KEYWORDS = 2

BGM_SEARCH_URL = "https://api.bgm.tv/search/subject/"
BGM_ALIAS_TAKE = 2

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)


# ---------------------------------------------------------------------- helpers


def _expand_queries_offline(word: str) -> list[str]:
    """Cheap, offline-only expansion: original + Simplified/Traditional."""
    out: list[str] = []
    seen: set[str] = set()

    def add(s: str) -> None:
        s = (s or "").strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)

    add(word)
    try:
        add(zhconv.convert(word, "zh-tw"))
        add(zhconv.convert(word, "zh-cn"))
    except Exception:  # noqa: BLE001 — zhconv shouldn't fail on text, but be safe
        pass
    return out


def _cjk_set(s: str) -> set[str]:
    """Set of CJK Unified ideographs in *s*."""
    return {c for c in s if "\u4e00" <= c <= "\u9fff"}


def _looks_related(word: str, alias: str) -> bool:
    """Cheap relevance filter for BGM result names."""
    user_cjk = _cjk_set(word)
    if not user_cjk:
        return True
    alias_cjk = _cjk_set(alias)
    return len(user_cjk & alias_cjk) >= 2


async def _bgm_aliases(word: str, client: httpx.AsyncClient) -> list[str]:
    """Fetch top BGM_ALIAS_TAKE subjects and return their JP/CN names."""
    try:
        url = f"{BGM_SEARCH_URL}{urllib.parse.quote(word, safe='')}"
        resp = await client.get(
            url,
            params={"type": 2, "responseGroup": "small", "max_results": BGM_ALIAS_TAKE},
            timeout=5.0,
        )
        resp.raise_for_status()
        body = resp.json()
    except Exception as exc:  # noqa: BLE001
        log.debug("bgm alias lookup failed for %r: %s", word, exc)
        return []

    out: list[str] = []
    seen: set[str] = set()
    for s in (body.get("list") or [])[:BGM_ALIAS_TAKE]:
        names = [(s.get("name") or "").strip(), (s.get("name_cn") or "").strip()]
        if not any(_looks_related(word, n) for n in names if n):
            continue
        for v in names:
            if v and v not in seen:
                seen.add(v)
                out.append(v)
        name_cn = names[1]
        if name_cn:
            try:
                trad = zhconv.convert(name_cn, "zh-tw")
                if trad and trad != name_cn and trad not in seen:
                    seen.add(trad)
                    out.append(trad)
            except Exception:  # noqa: BLE001
                pass
    return out


async def _fetch_acgn_page(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    word: str,
    page: int,
    limit: int,
) -> tuple[list[dict[str, Any]], bool]:
    """One acgn.es page. Returns ``(hits, busy)``."""
    async with sem:
        for attempt in range(3):
            try:
                resp = await client.get(
                    ACGN_SEARCH_URL,
                    params={
                        "cid": 0,
                        "page": page,
                        "limit": limit,
                        "word": word,
                        "sort": "time",
                        "file_suffix": "",
                    },
                    headers={
                        "User-Agent": _UA,
                        "Accept": "application/json",
                        "Referer": "https://search.acgn.es/",
                    },
                    timeout=10.0,
                )
                if resp.status_code == 400:
                    await asyncio.sleep(0.4 * (attempt + 1))
                    continue
                resp.raise_for_status()
                body = resp.json()
            except httpx.HTTPStatusError:
                return [], False
            except Exception as exc:  # noqa: BLE001
                log.debug("acgn fetch error (word=%r page=%d): %s", word, page, exc)
                return [], False
            code = body.get("code")
            if code == 0:
                return body.get("data") or [], False
            if code == 3:
                await asyncio.sleep(0.4 * (attempt + 1))
                continue
            return [], False
        log.info("acgn busy after retries (word=%r page=%d)", word, page)
        return [], True


async def _fetch_one_query(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    word: str,
    limit: int,
    start_page: int = 0,
) -> tuple[list[dict[str, Any]], bool]:
    """Walk acgn.es pages until we've got ``limit`` hits OR the index is
    exhausted. Returns ``(hits, partial)``."""
    out: list[dict[str, Any]] = []
    remaining = max(1, int(limit))
    page = max(0, int(start_page))
    partial = False
    while remaining > 0:
        page_size = min(remaining, ACGN_PAGE_SIZE)
        hits, busy = await _fetch_acgn_page(client, sem, word, page, page_size)
        if busy and not hits:
            partial = True
            break
        if not hits:
            break
        out.extend(hits)
        remaining -= len(hits)
        page += 1
        if len(hits) < page_size:
            break
        if busy:
            partial = True
            break
    return out, partial


async def _fetch_one_query_deep(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    word: str,
    on_chunk,
) -> bool:
    """Long-haul page walker for a single keyword, no upper hit cap.

    Calls ``on_chunk(hits)`` after every non-empty page so the caller
    can incrementally store / observe progress. Returns ``partial``.

    Stops on:
    * ``DEEP_EMPTY_STREAK_STOP`` consecutive empty (no hits) pages, OR
    * ``DEEP_MAX_PAGES_PER_KW`` total pages walked, OR
    * a non-busy page returning fewer than ``ACGN_PAGE_SIZE`` (= last page).
    """
    page = 0
    empty_streak = 0
    partial = False
    while page < DEEP_MAX_PAGES_PER_KW:
        hits, busy = await _fetch_acgn_page(client, sem, word, page, ACGN_PAGE_SIZE)
        if busy and not hits:
            partial = True
            empty_streak += 1
            if empty_streak >= DEEP_EMPTY_STREAK_STOP:
                break
            await asyncio.sleep(DEEP_PAGE_SLEEP * 2)
            page += 1
            continue
        if not hits:
            empty_streak += 1
            if empty_streak >= DEEP_EMPTY_STREAK_STOP:
                break
            page += 1
            continue
        empty_streak = 0
        try:
            on_chunk(hits)
        except Exception as exc:  # noqa: BLE001
            log.warning("deep on_chunk failed for %r p=%d: %s", word, page, exc)
        if len(hits) < ACGN_PAGE_SIZE:
            # Last page for this keyword.
            break
        page += 1
        await asyncio.sleep(DEEP_PAGE_SLEEP)
    log.info(
        "deep scrape: word=%r pages_walked=%d empty_streak=%d partial=%s",
        word, page + 1, empty_streak, partial,
    )
    return partial


def _normalize_link(h: dict[str, Any]) -> tuple[str, int] | None:
    """Extract ``(channel_id, msg_id)`` from a hit for dedup."""
    ch_raw = h.get("channel_id")
    mid_raw = h.get("msg_id")
    if ch_raw in (None, "") or mid_raw is None:
        return None
    try:
        return str(ch_raw), int(mid_raw)
    except (TypeError, ValueError):
        return None


def _annotate_hit(h: dict[str, Any]) -> dict[str, Any]:
    """Attach parsed_episode / parsed_quality / parsed_group to a hit."""
    text = h.get("text") or ""
    parsed = parse_filename(text)
    if parsed is not None:
        h["parsed_episode"] = parsed.episode
        h["parsed_quality"] = list(parsed.quality)
        h["parsed_group"] = parsed.group
    else:
        h["parsed_episode"] = None
        h["parsed_quality"] = extract_quality(text)
        h["parsed_group"] = None
    return h


# --------------------------------------------------------------------- coverage


def _episode_coverage(data: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute episode coverage stats over a hit list.

    Returns ``{min, max, known_count, missing_ranges, coverage_ratio}``,
    or empty fields if nothing parseable.
    """
    eps: set[int] = set()
    for h in data:
        ep = h.get("parsed_episode")
        if isinstance(ep, int) and ep > 0 and ep < 100000:
            eps.add(ep)
    if not eps:
        return {
            "min": None, "max": None, "known_count": 0,
            "missing_ranges": [], "coverage_ratio": 0.0,
        }
    lo, hi = min(eps), max(eps)
    span = hi - lo + 1
    known = len(eps)
    coverage_ratio = round(known / span, 4) if span else 1.0

    # Build [start, end] ranges of *missing* episode numbers between lo..hi.
    missing: list[list[int]] = []
    cur_start: int | None = None
    for n in range(lo, hi + 1):
        if n in eps:
            if cur_start is not None:
                missing.append([cur_start, n - 1])
                cur_start = None
        else:
            if cur_start is None:
                cur_start = n
    if cur_start is not None:
        missing.append([cur_start, hi])

    # Cap the missing-ranges list length so the response stays small.
    if len(missing) > 50:
        missing = missing[:50]

    return {
        "min": lo,
        "max": hi,
        "known_count": known,
        "missing_ranges": missing,
        "coverage_ratio": coverage_ratio,
    }


def _needs_deep(coverage: dict[str, Any], partial: bool) -> bool:
    """Decide whether to fire a deep-scrape based on coverage + partial."""
    if partial:
        return True
    mx = coverage.get("max")
    if isinstance(mx, int) and mx >= DEEP_TRIGGER_MAX_EPISODE:
        return True
    ratio = coverage.get("coverage_ratio") or 0.0
    if isinstance(mx, int) and mx >= 50 and ratio < DEEP_COVERAGE_THRESHOLD:
        return True
    return False


# --------------------------------------------------------------------- scrape


async def _scrape_full(
    word: str, limit: int, bgm: bool, page: int = 0,
) -> dict[str, Any]:
    """The cold-path scrape (bounded by ``limit`` per alias)."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        candidates = _expand_queries_offline(word)
        if bgm:
            extra = await _bgm_aliases(word, client)
            for a in extra:
                if a not in candidates:
                    candidates.append(a)

        sem = asyncio.Semaphore(ACGN_CONCURRENCY)
        results = await asyncio.gather(
            *(
                _fetch_one_query(client, sem, q, limit, start_page=page)
                for q in candidates
            ),
            return_exceptions=False,
        )

    seen: set[tuple[str, int]] = set()
    merged: list[dict[str, Any]] = []
    partial = False
    for keyword, (hits, was_partial) in zip(candidates, results):
        if was_partial:
            partial = True
        for h in hits:
            key = _normalize_link(h)
            if key is None or key in seen:
                continue
            seen.add(key)
            annotated = _annotate_hit(dict(h))
            annotated["matched_keyword"] = keyword
            merged.append(annotated)

    return {
        "data": merged,
        "keywords_used": candidates,
        "partial": partial,
    }


async def _word_lock(word: str) -> asyncio.Lock:
    async with _LOCKS_GUARD:
        lock = _WORD_LOCKS.get(word)
        if lock is None:
            lock = asyncio.Lock()
            _WORD_LOCKS[word] = lock
        return lock


async def _refresh_background(word: str, limit: int, bgm: bool) -> None:
    """Bounded re-scrape — used for normal stale entries."""
    lock = await _word_lock(word)
    if lock.locked():
        return
    async with lock:
        try:
            payload = await _scrape_full(word, limit=limit, bgm=bgm)
        except Exception as exc:  # noqa: BLE001
            log.warning("background refresh failed for %r: %s", word, exc)
            return
        anime_cache.put(
            word,
            data=payload["data"],
            keywords_used=payload["keywords_used"],
            partial=payload["partial"],
        )


def _schedule_refresh(word: str, limit: int, bgm: bool) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.create_task(_refresh_background(word, limit, bgm))


# --------------------------------------------------------------------- deep


async def _deep_scrape(word: str, bgm: bool) -> None:
    """Walk acgn.es as deep as we can for ``word`` and merge into cache.

    Processes keywords with limited parallelism (DEEP_PARALLEL_KEYWORDS)
    so we don't trigger acgn.es' "server busy" mode. Each non-empty page
    is merged into the cache immediately so foreground requests during
    the scrape see partial progress.
    """
    if word in _DEEP_RUNNING:
        log.debug("deep scrape already running for %r, skipping", word)
        return

    lock = await _word_lock(word)
    # Avoid blocking; if some other task holds the lock just bail.
    if lock.locked():
        return

    _DEEP_RUNNING.add(word)
    try:
        async with lock:
            log.info("deep scrape: starting for word=%r", word)
            t0 = time.monotonic()

            async with httpx.AsyncClient(timeout=15.0) as client:
                candidates = _expand_queries_offline(word)
                if bgm:
                    extra = await _bgm_aliases(word, client)
                    for a in extra:
                        if a not in candidates:
                            candidates.append(a)

                sem = asyncio.Semaphore(ACGN_CONCURRENCY)
                kw_sem = asyncio.Semaphore(DEEP_PARALLEL_KEYWORDS)
                seen_keys: set[tuple[str, int]] = set()
                # Seed dedup with whatever's already cached.
                cached = anime_cache.get(word)
                if cached is not None:
                    for h in cached.data:
                        k = _normalize_link(h)
                        if k:
                            seen_keys.add(k)

                lock_per_kw = asyncio.Lock()  # protects seen_keys

                def make_on_chunk(keyword: str):
                    def _on_chunk(hits: list[dict[str, Any]]) -> None:
                        # Run dedup + merge synchronously inside the
                        # event loop; SQLite ops are quick.
                        new_annotated: list[dict[str, Any]] = []
                        for h in hits:
                            k = _normalize_link(h)
                            if k is None or k in seen_keys:
                                continue
                            seen_keys.add(k)
                            ann = _annotate_hit(dict(h))
                            ann["matched_keyword"] = keyword
                            new_annotated.append(ann)
                        if new_annotated:
                            anime_cache.put(
                                word,
                                data=new_annotated,
                                keywords_used=candidates,
                                partial=True,  # still running
                                merge=True,
                            )
                    return _on_chunk

                async def _run_one(kw: str) -> bool:
                    async with kw_sem:
                        return await _fetch_one_query_deep(
                            client, sem, kw, make_on_chunk(kw),
                        )

                results = await asyncio.gather(
                    *(_run_one(kw) for kw in candidates),
                    return_exceptions=True,
                )

            partial = False
            for r in results:
                if isinstance(r, Exception):
                    log.warning("deep scrape: keyword raised: %s", r)
                    partial = True
                elif r:
                    partial = True

            # Final pass: rewrite the partial flag on whatever we have.
            cached = anime_cache.get(word)
            final_data = cached.data if cached is not None else []
            anime_cache.put(
                word,
                data=final_data,
                keywords_used=candidates,
                partial=partial,
                merge=False,
            )
            log.info(
                "deep scrape: done word=%r total=%d partial=%s elapsed=%.1fs",
                word, len(final_data), partial, time.monotonic() - t0,
            )
    finally:
        _DEEP_RUNNING.discard(word)


def _schedule_deep(word: str, bgm: bool) -> None:
    if word in _DEEP_RUNNING:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.create_task(_deep_scrape(word, bgm))


# --------------------------------------------------------------------- endpoint


@router.get("/anime/search")
async def anime_search(
    word: str = Query(..., min_length=1, description="User keyword (Chinese / Japanese / English)"),
    page: int = Query(0, ge=0, description="Offset for the underlying acgn.es paging (0-based)"),
    limit: int = Query(240, ge=1, le=2000, description="Approx total hits per alias for the foreground scrape"),
    bgm: bool = Query(True, description="Set false to skip bgm.tv alias lookup"),
    force: bool = Query(False, description="Bypass the cache and re-scrape"),
    deep: bool = Query(False, description="Force a background deep scrape regardless of coverage"),
) -> dict[str, Any]:
    """Aggregate search across acgn.es using user-keyword aliases.

    Serves from cache when warm. For long-running shows (Conan / One
    Piece / Crayon Shin-chan / ...) automatically fires a background
    *deep* scrape that walks acgn.es page-by-page and merges every page
    into the cache, so subsequent requests see fewer episode gaps.
    """
    word = word.strip()
    if not word:
        raise HTTPException(400, "word must not be empty")

    # --- cache fast path ----------------------------------------------------
    if not force and page == 0:
        cached = anime_cache.get(word)
        if cached is not None:
            coverage = _episode_coverage(cached.data)
            need_deep = deep or _needs_deep(coverage, cached.partial)
            if not cached.fresh or cached.partial or need_deep:
                if need_deep:
                    _schedule_deep(word, bgm)
                else:
                    _schedule_refresh(word, limit, bgm)
            return {
                "code": 0,
                "data": cached.data,
                "total": cached.total,
                "keywords_used": cached.keywords_used,
                "partial": cached.partial,
                "cached": True,
                "fresh": cached.fresh,
                "age_seconds": cached.age,
                "deep_running": word in _DEEP_RUNNING,
                "episode_coverage": coverage,
            }

    # --- cold path with deadline -------------------------------------------
    scrape_task = asyncio.create_task(_scrape_full(word, limit, bgm, page))
    try:
        payload = await asyncio.wait_for(
            asyncio.shield(scrape_task), timeout=FOREGROUND_TIMEOUT_S,
        )
        timed_out = False
    except asyncio.TimeoutError:
        timed_out = True
        payload = None

    if timed_out:
        async def _store_when_ready() -> None:
            try:
                result = await scrape_task
            except Exception as exc:  # noqa: BLE001
                log.warning("foreground scrape later failed for %r: %s", word, exc)
                return
            anime_cache.put(
                word,
                data=result["data"],
                keywords_used=result["keywords_used"],
                partial=result["partial"],
            )

        asyncio.create_task(_store_when_ready())
        cached = anime_cache.get(word)
        if cached is not None:
            coverage = _episode_coverage(cached.data)
            if deep or _needs_deep(coverage, True):
                _schedule_deep(word, bgm)
            return {
                "code": 0,
                "data": cached.data,
                "total": cached.total,
                "keywords_used": cached.keywords_used,
                "partial": True,
                "cached": True,
                "fresh": False,
                "age_seconds": cached.age,
                "deep_running": word in _DEEP_RUNNING,
                "episode_coverage": coverage,
            }
        # No cache and the scrape is still running.
        if deep:
            _schedule_deep(word, bgm)
        return {
            "code": 0,
            "data": [],
            "total": 0,
            "keywords_used": _expand_queries_offline(word),
            "partial": True,
            "cached": False,
            "fresh": False,
            "age_seconds": 0,
            "deep_running": word in _DEEP_RUNNING,
            "episode_coverage": {
                "min": None, "max": None, "known_count": 0,
                "missing_ranges": [], "coverage_ratio": 0.0,
            },
        }

    # Foreground scrape finished within the deadline.
    if page == 0:
        anime_cache.put(
            word,
            data=payload["data"],
            keywords_used=payload["keywords_used"],
            partial=payload["partial"],
        )

    coverage = _episode_coverage(payload["data"])
    if deep or _needs_deep(coverage, payload["partial"]):
        _schedule_deep(word, bgm)

    return {
        "code": 0,
        "data": payload["data"],
        "total": len(payload["data"]),
        "keywords_used": payload["keywords_used"],
        "partial": payload["partial"],
        "cached": False,
        "fresh": True,
        "age_seconds": 0,
        "deep_running": word in _DEEP_RUNNING,
        "episode_coverage": coverage,
    }


@router.get("/anime/cache/stats")
async def anime_cache_stats() -> dict[str, Any]:
    """Tiny diagnostic for the search cache (entry count + total hits)."""
    base = anime_cache.stats()
    base["deep_running"] = sorted(_DEEP_RUNNING)
    return base


@router.post("/anime/deep_scrape")
async def anime_trigger_deep(
    word: str = Query(..., min_length=1),
    bgm: bool = Query(True),
) -> dict[str, Any]:
    """Manually kick off (or re-kick) a background deep scrape for ``word``.

    Returns immediately. Poll ``/anime/search?word=<word>`` to watch
    ``episode_coverage.known_count`` climb.
    """
    word = word.strip()
    if not word:
        raise HTTPException(400, "word must not be empty")
    if word in _DEEP_RUNNING:
        return {"ok": True, "started": False, "reason": "already running"}
    _schedule_deep(word, bgm)
    return {"ok": True, "started": True}
