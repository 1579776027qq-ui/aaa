"""FastAPI streaming proxy.

Endpoints:
    GET  /play/{episode_id}     — stream the video from TG. Supports ``Range``.
    GET  /by_link/{channel}/{msg_id} — same, but by raw (channel, msg_id).
    GET  /health                — JSON {ok, telethon_connected, episodes_indexed}
    GET  /list                  — debug: list episodes (?series_id, ?season)

Key invariants (per spec Section 10):
- ``StreamingResponse`` is fed an *async* generator.
- All Range validation must happen BEFORE the generator is created — once a
  status code goes out, we can't change our mind.

Performance notes:
- Streaming uses N independent MTProto connections via :func:`fast_download.stream_parallel`,
  giving true network-level parallelism (Telethon's ``iter_download`` funnels
  same-DC concurrent calls through a single socket).
"""
from __future__ import annotations

import json
import logging
import re
from typing import AsyncIterator

from fastapi import FastAPI, HTTPException, Header, Request
from fastapi.responses import JSONResponse, StreamingResponse

from . import anime_cache, db, tv_db
from .config import load_config
from .fast_download import stream_parallel
from .tg_client import get_client
from .acgn_router import router as acgn_router
from .tmdb_router import router as tmdb_router
from .tv_router import router as tv_router

log = logging.getLogger(__name__)

_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)$")

cfg = load_config()
app = FastAPI(title="tg_anime proxy")
app.include_router(tv_router)
app.include_router(tmdb_router)
app.include_router(acgn_router)


@app.on_event("startup")
async def _startup() -> None:
    db.init(cfg.paths.db_path)
    tv_db.init()
    anime_cache.init(cfg.paths.db_path)
    # Connect Telethon eagerly so the first /play call doesn't pay the
    # connect cost.
    try:
        await get_client(cfg)
    except Exception as exc:  # noqa: BLE001
        log.error("Telethon failed to start: %s", exc)


@app.get("/health")
async def health() -> JSONResponse:
    connected = False
    try:
        client = await get_client(cfg)
        connected = client.is_connected()
    except Exception as exc:  # noqa: BLE001
        log.warning("health: telethon not ready: %s", exc)
    return JSONResponse({
        "ok": True,
        "telethon_connected": connected,
        "episodes_indexed": db.count_episodes(),
    })


@app.get("/list")
async def list_episodes(
    series_id: int | None = None,
    season: int | None = None,
    limit: int = 200,
) -> JSONResponse:
    rows = db.list_episodes(series_id=series_id, season=season, limit=limit)
    out = []
    for r in rows:
        d = dict(r)
        # quality is stored as JSON string; decode for convenience.
        if d.get("quality"):
            try:
                d["quality"] = json.loads(d["quality"])
            except json.JSONDecodeError:
                pass
        out.append(d)
    return JSONResponse(out)


def _parse_range(header: str | None, total: int) -> tuple[int, int, bool]:
    """Return ``(start, end_inclusive, is_partial)``.

    Raises :class:`HTTPException` 416 on a malformed or unsatisfiable range.
    """
    if not header:
        return 0, total - 1, False

    m = _RANGE_RE.match(header.strip())
    if not m:
        raise HTTPException(status_code=416, detail="Malformed Range header")

    s_raw, e_raw = m.group(1), m.group(2)
    if s_raw == "" and e_raw == "":
        raise HTTPException(status_code=416, detail="Malformed Range header")

    if s_raw == "":
        # Suffix: last N bytes.
        length = int(e_raw)
        if length <= 0:
            raise HTTPException(status_code=416, detail="Bad suffix length")
        start = max(0, total - length)
        end = total - 1
    else:
        start = int(s_raw)
        end = int(e_raw) if e_raw else total - 1

    if start < 0 or end >= total or start > end:
        raise HTTPException(status_code=416, detail="Range not satisfiable")
    return start, end, True


def _resolve_parallel_connections() -> int:
    """Backward-compatible config lookup for ``parallel_connections``.

    Falls back to legacy ``parallel_workers`` if the new name is unset.
    """
    n = getattr(cfg.proxy, "parallel_connections", None)
    if n is None:
        n = getattr(cfg.proxy, "parallel_workers", 8)
    return max(1, int(n))


async def _stream_message(
    channel: str,
    msg_id: int,
    start: int,
    content_length: int,
) -> AsyncIterator[bytes]:
    """Parallel MTProto streaming via :func:`stream_parallel`.

    Opens N independent MTProto senders (``cfg.proxy.parallel_connections``)
    on the file's DC, each fetching every N-th part. Bytes are yielded in
    offset order with the first/last chunks trimmed so total output
    matches ``content_length`` exactly.
    """
    client = await get_client(cfg)
    msg = await client.get_messages(channel, ids=msg_id)
    if not msg or not msg.file:
        # We've already sent headers by the time we get here, so the only
        # signal is to close the connection. Yield nothing.
        log.warning("Streaming aborted: msg missing channel=%s msg=%s",
                    channel, msg_id)
        return

    part_size = int(cfg.proxy.request_size)
    n_conns = _resolve_parallel_connections()

    async for chunk in stream_parallel(
        client, msg, start, content_length,
        n_connections=n_conns, part_size=part_size,
    ):
        yield chunk


@app.get("/play/{episode_id}")
async def play(
    episode_id: int,
    request: Request,
    range_header: str | None = Header(default=None, alias="Range"),
) -> StreamingResponse:
    row = db.get_episode(episode_id)
    if row is None:
        raise HTTPException(status_code=404, detail="episode not found")

    total = row["file_size"] or 0
    if total <= 0:
        raise HTTPException(status_code=500, detail="episode missing file_size")

    start, end, is_partial = _parse_range(range_header, total)
    content_length = end - start + 1
    mime = row["mime_type"] or "video/mp4"

    headers = {
        "Content-Type": mime,
        "Accept-Ranges": "bytes",
        "Content-Length": str(content_length),
        "Cache-Control": "no-store",
    }
    status_code = 200
    if is_partial:
        headers["Content-Range"] = f"bytes {start}-{end}/{total}"
        status_code = 206

    return StreamingResponse(
        _stream_message(row["channel"], row["msg_id"], start, content_length),
        status_code=status_code,
        headers=headers,
        media_type=mime,
    )


@app.get("/by_link/{channel}/{msg_id}")
async def play_by_link(
    channel: str,
    msg_id: int,
    request: Request,
    range_header: str | None = Header(default=None, alias="Range"),
) -> StreamingResponse:
    """Stream by (channel, msg_id) directly — no DB lookup.

    Lets external indexers (e.g. ``search.acgn.es``) point straight at a
    Telegram message without us pre-importing it.
    """
    client = await get_client(cfg)
    msg = await client.get_messages(channel, ids=msg_id)
    if not msg or not msg.file:
        raise HTTPException(status_code=404, detail="message has no file")

    total = int(msg.file.size or 0)
    if total <= 0:
        raise HTTPException(status_code=500, detail="message missing file_size")

    start, end, is_partial = _parse_range(range_header, total)
    content_length = end - start + 1
    mime = msg.file.mime_type or "video/mp4"

    headers = {
        "Content-Type": mime,
        "Accept-Ranges": "bytes",
        "Content-Length": str(content_length),
        "Cache-Control": "no-store",
    }
    status_code = 206 if is_partial else 200
    if is_partial:
        headers["Content-Range"] = f"bytes {start}-{end}/{total}"

    return StreamingResponse(
        _stream_message(channel, msg_id, start, content_length),
        status_code=status_code,
        headers=headers,
        media_type=mime,
    )


def run() -> None:
    """Convenience launcher: ``python -m tg_anime.proxy``."""
    import uvicorn  # local import to keep import-time light
    uvicorn.run(
        "tg_anime.proxy:app",
        host=cfg.proxy.host,
        port=int(cfg.proxy.port),
        log_level=cfg.logging.level.lower(),
    )


if __name__ == "__main__":
    run()
