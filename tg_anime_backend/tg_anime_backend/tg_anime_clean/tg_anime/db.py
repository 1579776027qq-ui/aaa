"""SQLite layer.

Schema mirrors spec Section 5. All functions are sync (``sqlite3``); the
indexer / proxy call them from async code via direct invocation because each
call is cheap and short-lived. If contention ever becomes an issue we can
swap in ``aiosqlite``.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

# Python 3.12 deprecated the implicit datetime adapter; register one ourselves
# so we don't pollute logs with warnings on every insert.
sqlite3.register_adapter(datetime, lambda d: d.isoformat(sep=" "))

_SCHEMA = """
CREATE TABLE IF NOT EXISTS series (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  name          TEXT NOT NULL UNIQUE,
  display_name  TEXT,
  alt_names     TEXT,
  year          INTEGER,
  poster_url    TEXT,
  tmdb_id       INTEGER,
  first_seen    DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS episodes (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  channel      TEXT    NOT NULL,
  msg_id       INTEGER NOT NULL,
  series_id    INTEGER NOT NULL REFERENCES series(id),
  season       INTEGER NOT NULL DEFAULT 1,
  episode      INTEGER NOT NULL,
  file_name    TEXT,
  file_size    INTEGER,
  mime_type    TEXT,
  duration     INTEGER,
  quality      TEXT,
  caption      TEXT,
  posted_at    DATETIME,
  indexed_at   DATETIME DEFAULT CURRENT_TIMESTAMP,
  strm_path    TEXT,
  UNIQUE(channel, msg_id)
);

CREATE INDEX IF NOT EXISTS idx_ep_series  ON episodes(series_id);
CREATE INDEX IF NOT EXISTS idx_ep_posted  ON episodes(posted_at);
CREATE INDEX IF NOT EXISTS idx_ep_sseason ON episodes(series_id, season, episode);
"""


_lock = threading.RLock()
_conn: sqlite3.Connection | None = None
_db_path: Path | None = None


def init(db_path: str | Path) -> sqlite3.Connection:
    """Open (or re-use) the connection and ensure the schema exists.

    Idempotent — safe to call multiple times.
    """
    global _conn, _db_path
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        if _conn is not None and _db_path == p:
            return _conn
        if _conn is not None:
            _conn.close()
        _conn = sqlite3.connect(
            str(p),
            check_same_thread=False,
            detect_types=sqlite3.PARSE_DECLTYPES,
        )
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL;")
        _conn.execute("PRAGMA foreign_keys=ON;")
        _conn.executescript(_SCHEMA)
        _conn.commit()
        _db_path = p
        return _conn


def _require_conn() -> sqlite3.Connection:
    if _conn is None:
        raise RuntimeError("db.init() must be called before any other db function")
    return _conn


def close() -> None:
    global _conn
    with _lock:
        if _conn is not None:
            _conn.close()
            _conn = None


# ---------------------------------------------------------------------------
# Series
# ---------------------------------------------------------------------------

def get_or_create_series(name: str, display_name: str | None = None) -> int:
    """Return ``series.id`` for ``name``, inserting a new row if necessary."""
    conn = _require_conn()
    with _lock:
        row = conn.execute(
            "SELECT id FROM series WHERE name = ?", (name,)
        ).fetchone()
        if row:
            return int(row["id"])
        cur = conn.execute(
            "INSERT INTO series(name, display_name) VALUES (?, ?)",
            (name, display_name or name),
        )
        conn.commit()
        return int(cur.lastrowid)


def get_series(series_id: int) -> sqlite3.Row | None:
    return _require_conn().execute(
        "SELECT * FROM series WHERE id = ?", (series_id,)
    ).fetchone()


# ---------------------------------------------------------------------------
# Episodes
# ---------------------------------------------------------------------------

def get_max_msg_id(channel: str) -> int:
    row = _require_conn().execute(
        "SELECT COALESCE(MAX(msg_id), 0) AS m FROM episodes WHERE channel = ?",
        (channel,),
    ).fetchone()
    return int(row["m"]) if row else 0


def insert_episode(
    *,
    channel: str,
    msg_id: int,
    series_id: int,
    season: int,
    episode: int,
    file_name: str | None,
    file_size: int | None,
    mime_type: str | None,
    duration: int | None,
    quality: str | list[str] | None,
    caption: str | None,
    posted_at: datetime | None,
) -> int:
    """Insert a new episode row (or return existing id on conflict).

    ``quality`` is stored as a JSON string; callers may pass a list.
    """
    conn = _require_conn()
    if isinstance(quality, list):
        quality = json.dumps(quality, ensure_ascii=False)
    with _lock:
        existing = conn.execute(
            "SELECT id FROM episodes WHERE channel = ? AND msg_id = ?",
            (channel, msg_id),
        ).fetchone()
        if existing:
            return int(existing["id"])
        cur = conn.execute(
            """
            INSERT INTO episodes(
                channel, msg_id, series_id, season, episode,
                file_name, file_size, mime_type, duration, quality,
                caption, posted_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                channel, msg_id, series_id, season, episode,
                file_name, file_size, mime_type, duration, quality,
                caption, posted_at,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)


def update_strm_path(episode_id: int, strm_path: str | Path) -> None:
    conn = _require_conn()
    with _lock:
        conn.execute(
            "UPDATE episodes SET strm_path = ? WHERE id = ?",
            (str(strm_path), episode_id),
        )
        conn.commit()


def get_episode(episode_id: int) -> sqlite3.Row | None:
    return _require_conn().execute(
        "SELECT * FROM episodes WHERE id = ?", (episode_id,)
    ).fetchone()


def count_episodes() -> int:
    row = _require_conn().execute("SELECT COUNT(*) AS c FROM episodes").fetchone()
    return int(row["c"]) if row else 0


def list_episodes(
    *,
    series_id: int | None = None,
    season: int | None = None,
    limit: int = 200,
) -> list[sqlite3.Row]:
    sql = "SELECT * FROM episodes"
    clauses: list[str] = []
    params: list[Any] = []
    if series_id is not None:
        clauses.append("series_id = ?")
        params.append(series_id)
    if season is not None:
        clauses.append("season = ?")
        params.append(season)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY season, episode LIMIT ?"
    params.append(limit)
    return list(_require_conn().execute(sql, params).fetchall())


__all__ = [
    "init", "close",
    "get_or_create_series", "get_series",
    "get_max_msg_id", "insert_episode", "update_strm_path",
    "get_episode", "count_episodes", "list_episodes",
]
