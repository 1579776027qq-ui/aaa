"""SQLite-backed cache for ``/anime/search`` responses.

The cache lets us:

1. Serve repeat searches instantly without re-scraping acgn.es.
2. Survive acgn.es' "server busy" rate-limit by handing the user whatever
   we already have (possibly partial) while a background task continues
   scraping in the background.
3. Pin long-running shows (One Piece, Conan, Crayon Shin-chan…) for 30
   days so we don't pay the cost of re-walking 20+ pages every search.

Schema
~~~~~~
``search_cache`` (``word`` is PK, case-sensitive):

    word           TEXT PRIMARY KEY        — user query, normalized (strip + lower for ascii)
    payload        BLOB                    — gzipped JSON of {data, keywords_used}
    total          INTEGER                 — len(data) at write time
    ts             INTEGER                 — unix ts of the write
    ttl            INTEGER                 — seconds until stale
    partial        INTEGER                 — 0/1; 1 = the snapshot was partial

The cache module is sync (sqlite3 with ``check_same_thread=False``). All
mutations go through ``_LOCK`` so the FastAPI threadpool can safely call
``put`` from multiple workers.
"""
from __future__ import annotations

import gzip
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_LOCK = threading.Lock()
_CONN: sqlite3.Connection | None = None
_DB_PATH: Path | None = None

# TTL defaults (seconds).
DEFAULT_TTL = 60 * 60           # 1 hour for normal-length shows
LONG_SHOW_TTL = 60 * 60 * 24 * 30  # 30 days for >500-episode aggregates
LONG_SHOW_THRESHOLD = 500

# How long an entry stays *servable* past its TTL. After this we treat
# the entry as if it never existed and the user pays the full re-scrape.
STALE_GRACE = 60 * 60 * 24 * 7  # 1 week

_SCHEMA = """
CREATE TABLE IF NOT EXISTS search_cache (
  word     TEXT PRIMARY KEY,
  payload  BLOB NOT NULL,
  total    INTEGER NOT NULL,
  ts       INTEGER NOT NULL,
  ttl      INTEGER NOT NULL,
  partial  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS search_cache_ts ON search_cache (ts);
"""


def init(db_path: str | Path) -> None:
    """Open (or reopen) the cache DB."""
    global _CONN, _DB_PATH
    with _LOCK:
        if _CONN is not None:
            try:
                _CONN.close()
            except Exception:  # noqa: BLE001
                pass
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(db_path),
            check_same_thread=False,
            isolation_level=None,  # autocommit
        )
        conn.executescript(_SCHEMA)
        _CONN = conn
        _DB_PATH = Path(db_path)
        log.info("anime_cache initialized at %s", db_path)


def _conn() -> sqlite3.Connection:
    if _CONN is None:
        raise RuntimeError("anime_cache.init() not called")
    return _CONN


def _normalize(word: str) -> str:
    return (word or "").strip()


def ttl_for_total(total: int) -> int:
    """Pick a TTL based on hit count. Long-running aggregates get 30 days."""
    return LONG_SHOW_TTL if total >= LONG_SHOW_THRESHOLD else DEFAULT_TTL


class CachedEntry:
    __slots__ = ("data", "keywords_used", "total", "ts", "ttl", "partial")

    def __init__(self, *, data, keywords_used, total, ts, ttl, partial):
        self.data = data
        self.keywords_used = keywords_used
        self.total = total
        self.ts = ts
        self.ttl = ttl
        self.partial = partial

    @property
    def age(self) -> int:
        return int(time.time()) - self.ts

    @property
    def fresh(self) -> bool:
        return self.age < self.ttl

    @property
    def servable(self) -> bool:
        """True if the entry can still be served (within ttl + grace)."""
        return self.age < self.ttl + STALE_GRACE


def get(word: str) -> CachedEntry | None:
    """Look up a cached search. Returns ``None`` if missing or beyond grace."""
    key = _normalize(word)
    if not key:
        return None
    with _LOCK:
        row = _conn().execute(
            "SELECT payload, total, ts, ttl, partial FROM search_cache WHERE word=?",
            (key,),
        ).fetchone()
    if not row:
        return None
    payload_blob, total, ts, ttl, partial = row
    try:
        payload = json.loads(gzip.decompress(payload_blob).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        log.warning("anime_cache: payload decode failed for %r: %s", key, exc)
        return None
    entry = CachedEntry(
        data=payload.get("data") or [],
        keywords_used=payload.get("keywords_used") or [],
        total=total,
        ts=ts,
        ttl=ttl,
        partial=bool(partial),
    )
    if not entry.servable:
        # Don't even bother handing it to the caller. The background path
        # will refill on the next miss.
        return None
    return entry


def put(
    word: str,
    *,
    data: list[dict[str, Any]],
    keywords_used: list[str],
    partial: bool,
    ttl: int | None = None,
    merge: bool = False,
) -> int:
    """Upsert a cache row.

    When ``merge=True`` and a row already exists for ``word``, the new
    ``data`` is *merged* into the existing snapshot by ``(channel_id,
    msg_id)``: new hits are appended, existing hits are updated in place.
    This is what the long-show "deep scrape" path uses so that pulling
    pages 11..50 doesn't blow away pages 0..10.

    Returns the post-merge total hit count.
    """
    key = _normalize(word)
    if not key:
        return 0

    new_data = list(data or [])
    new_keywords = list(keywords_used or [])

    if merge:
        with _LOCK:
            row = _conn().execute(
                "SELECT payload FROM search_cache WHERE word=?", (key,),
            ).fetchone()
        if row:
            try:
                existing = json.loads(gzip.decompress(row[0]).decode("utf-8"))
            except Exception as exc:  # noqa: BLE001
                log.warning("anime_cache: cannot decode existing row for %r: %s", key, exc)
                existing = None
            if existing:
                old_data = list(existing.get("data") or [])
                old_keywords = list(existing.get("keywords_used") or [])
                # Build dedup index by (channel_id, msg_id) — same key the
                # router uses. Newer hits overwrite older entries so an
                # in-place re-scrape can correct stale parsed_episode etc.
                by_key: dict[tuple[str, int], dict[str, Any]] = {}
                order: list[tuple[str, int]] = []
                for h in old_data:
                    k = _hit_key(h)
                    if k is None:
                        continue
                    if k not in by_key:
                        order.append(k)
                    by_key[k] = h
                for h in new_data:
                    k = _hit_key(h)
                    if k is None:
                        continue
                    if k not in by_key:
                        order.append(k)
                    by_key[k] = h
                new_data = [by_key[k] for k in order]
                # Merge keyword lists (preserve order, dedup).
                seen_kw: set[str] = set()
                merged_kw: list[str] = []
                for kw in old_keywords + new_keywords:
                    if kw and kw not in seen_kw:
                        seen_kw.add(kw)
                        merged_kw.append(kw)
                new_keywords = merged_kw

    total = len(new_data)
    effective_ttl = int(ttl if ttl is not None else ttl_for_total(total))
    payload = {"data": new_data, "keywords_used": new_keywords}
    blob = gzip.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    with _LOCK:
        _conn().execute(
            "INSERT OR REPLACE INTO search_cache "
            "(word, payload, total, ts, ttl, partial) VALUES (?,?,?,?,?,?)",
            (key, blob, total, int(time.time()), effective_ttl, 1 if partial else 0),
        )
    log.info(
        "anime_cache: stored word=%r total=%d ttl=%ds partial=%s merge=%s",
        key, total, effective_ttl, partial, merge,
    )
    return total


def _hit_key(h: dict[str, Any]) -> tuple[str, int] | None:
    """Return ``(channel_id, msg_id)`` for a hit, or None if malformed."""
    ch = h.get("channel_id")
    mid = h.get("msg_id")
    if ch in (None, "") or mid is None:
        return None
    try:
        return str(ch), int(mid)
    except (TypeError, ValueError):
        return None


def stats() -> dict[str, Any]:
    with _LOCK:
        row = _conn().execute(
            "SELECT COUNT(*), COALESCE(SUM(total),0) FROM search_cache"
        ).fetchone()
    n, total_hits = row or (0, 0)
    return {"entries": n, "total_hits": total_hits, "path": str(_DB_PATH or "")}
