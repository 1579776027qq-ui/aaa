"""SQLite tables for the TV/movie pipeline (bot search → transfer → play).

Lives in the same database as ``db.py`` (anime metadata) but with its own
namespace. Kept separate so the anime side stays unchanged and we never
have to migrate two unrelated schemas together.

Tables:
- ``tv_hits``      — every search result we've ever seen (dedup'd by URL)
- ``tv_transfers`` — which hit got transferred to which OpenList path
"""
from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any

from . import db as _db

log = logging.getLogger(__name__)

_TV_SCHEMA = """
CREATE TABLE IF NOT EXISTS tv_hits (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  keyword      TEXT    NOT NULL,
  drive        TEXT    NOT NULL,           -- quark / aliyun / 115 / ...
  share_url    TEXT    NOT NULL UNIQUE,
  passcode     TEXT,                       -- extract code, may be NULL/empty
  title        TEXT,
  quality_json TEXT,                       -- json array: ["4K","HDR","Atmos"]
  bot_source   TEXT,                       -- "bot:Oscar4KBot"
  posted_at    TEXT,                       -- string, as bot reports it
  found_at     DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_tvhits_keyword ON tv_hits(keyword);
CREATE INDEX IF NOT EXISTS idx_tvhits_drive   ON tv_hits(drive);

CREATE TABLE IF NOT EXISTS tv_transfers (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  hit_id            INTEGER NOT NULL UNIQUE REFERENCES tv_hits(id),
  quark_folder_name TEXT    NOT NULL,         -- e.g. "F 方 女一 廾 4K高码率"
  openlist_dir      TEXT    NOT NULL,         -- /quark/来自：分享/<folder>
  main_file_path    TEXT,                     -- /quark/来自：分享/<folder>/big.mp4
  task_id           TEXT,
  duration_sec      REAL,
  transferred_at    DATETIME DEFAULT CURRENT_TIMESTAMP,
  last_played_at    DATETIME
);
"""


def init() -> None:
    """Create the TV-side tables if missing. Idempotent."""
    conn = _db._require_conn()  # uses anime.db's connection
    with _db._lock:
        conn.executescript(_TV_SCHEMA)
        conn.commit()


# --------------------------------------------------------------------- hits

def upsert_hit(
    *,
    keyword: str,
    drive: str,
    share_url: str,
    passcode: str,
    title: str,
    quality: list[str],
    bot_source: str,
    posted_at: str = "",
) -> int:
    """Insert or return the existing id for this share_url."""
    conn = _db._require_conn()
    with _db._lock:
        row = conn.execute(
            "SELECT id FROM tv_hits WHERE share_url = ?", (share_url,)
        ).fetchone()
        if row:
            return int(row["id"])
        cur = conn.execute(
            """
            INSERT INTO tv_hits
                (keyword, drive, share_url, passcode, title,
                 quality_json, bot_source, posted_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                keyword, drive, share_url, passcode, title,
                json.dumps(quality, ensure_ascii=False),
                bot_source, posted_at,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)


def get_hit(hit_id: int) -> sqlite3.Row | None:
    return _db._require_conn().execute(
        "SELECT * FROM tv_hits WHERE id = ?", (hit_id,)
    ).fetchone()


def list_hits_for_keyword(keyword: str, *, limit: int = 50) -> list[sqlite3.Row]:
    return list(_db._require_conn().execute(
        """
        SELECT * FROM tv_hits
         WHERE keyword = ?
         ORDER BY found_at DESC
         LIMIT ?
        """,
        (keyword, limit),
    ).fetchall())


def row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    if d.get("quality_json"):
        try:
            d["quality"] = json.loads(d["quality_json"])
        except json.JSONDecodeError:
            d["quality"] = []
    else:
        d["quality"] = []
    d.pop("quality_json", None)
    return d


# ---------------------------------------------------------------- transfers

def get_transfer_by_hit(hit_id: int) -> sqlite3.Row | None:
    return _db._require_conn().execute(
        "SELECT * FROM tv_transfers WHERE hit_id = ?", (hit_id,)
    ).fetchone()


def upsert_transfer(
    *,
    hit_id: int,
    quark_folder_name: str,
    openlist_dir: str,
    main_file_path: str | None,
    task_id: str | None,
    duration_sec: float,
) -> int:
    conn = _db._require_conn()
    with _db._lock:
        row = conn.execute(
            "SELECT id FROM tv_transfers WHERE hit_id = ?", (hit_id,)
        ).fetchone()
        if row:
            conn.execute(
                """
                UPDATE tv_transfers
                   SET quark_folder_name = ?,
                       openlist_dir = ?,
                       main_file_path = ?,
                       task_id = ?,
                       duration_sec = ?
                 WHERE id = ?
                """,
                (
                    quark_folder_name, openlist_dir, main_file_path,
                    task_id, duration_sec, row["id"],
                ),
            )
            conn.commit()
            return int(row["id"])
        cur = conn.execute(
            """
            INSERT INTO tv_transfers
                (hit_id, quark_folder_name, openlist_dir, main_file_path,
                 task_id, duration_sec)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                hit_id, quark_folder_name, openlist_dir, main_file_path,
                task_id, duration_sec,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)


def mark_played(transfer_id: int) -> None:
    conn = _db._require_conn()
    with _db._lock:
        conn.execute(
            "UPDATE tv_transfers SET last_played_at = CURRENT_TIMESTAMP WHERE id = ?",
            (transfer_id,),
        )
        conn.commit()


__all__ = [
    "init",
    "upsert_hit", "get_hit", "list_hits_for_keyword", "row_to_dict",
    "get_transfer_by_hit", "upsert_transfer", "mark_played",
]
