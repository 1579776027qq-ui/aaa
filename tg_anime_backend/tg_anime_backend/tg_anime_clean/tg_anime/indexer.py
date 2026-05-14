"""Telegram channel → DB + .strm indexer.

Public entry points:
    ``index_channel(channel, limit, dry_run=False)``  — scan one channel
    ``run()``                                         — scan all configured
    ``list_dialogs()``                                — list joined channels

CLI::

    python -m tg_anime.indexer                          # all channels
    python -m tg_anime.indexer --channel LoliHouse      # one channel
    python -m tg_anime.indexer --limit 500
    python -m tg_anime.indexer --dry-run                # parse only, no writes
    python -m tg_anime.indexer --list-dialogs           # discover @usernames
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Iterable

from telethon.errors import (
    ChannelPrivateError,
    FloodWaitError,
    UsernameInvalidError,
    UsernameNotOccupiedError,
)

from . import db, emby, strm
from .config import load_config
from .parser import parse_filename
from .tg_client import get_client

log = logging.getLogger(__name__)


def _is_video(msg, prefixes: Iterable[str]) -> bool:
    if not msg.file or not msg.file.mime_type:
        return False
    mime = msg.file.mime_type
    return any(mime.startswith(p) for p in prefixes)


def _skip_match(text: str, patterns: Iterable[str]) -> bool:
    return any(re.search(p, text) for p in patterns)


async def index_channel(
    channel: str,
    *,
    limit: int | None = None,
    dry_run: bool = False,
    cfg=None,
) -> int:
    """Scan one channel; returns the number of newly-indexed episodes."""
    cfg = cfg or load_config()
    client = await get_client(cfg)
    prefixes = list(cfg.indexer.video_mime_prefixes)
    skip_patterns = list(cfg.indexer.skip_patterns)
    limit = limit or cfg.indexer.max_messages_per_run

    last_msg_id = 0 if dry_run else db.get_max_msg_id(channel)
    log.info(
        "Scanning channel=%s limit=%s min_id=%s dry_run=%s",
        channel, limit, last_msg_id, dry_run,
    )

    new_count = 0

    try:
        msg_iter = client.iter_messages(
            channel, limit=limit, min_id=last_msg_id
        )
        async for msg in msg_iter:
            try:
                if not _is_video(msg, prefixes):
                    continue
                fname = msg.file.name if msg.file else ""
                caption = msg.text or ""
                hay = f"{fname} {caption}"
                if _skip_match(hay, skip_patterns):
                    log.debug("skip(pattern) channel=%s msg=%s name=%r",
                              channel, msg.id, fname)
                    continue

                parsed = parse_filename(fname) or parse_filename(caption)
                if parsed is None:
                    log.warning(
                        "unparseable channel=%s msg=%s name=%r caption=%r",
                        channel, msg.id, fname, caption[:80],
                    )
                    continue

                if dry_run:
                    log.info(
                        "DRY channel=%s msg=%s series=%r S%02dE%02d quality=%s",
                        channel, msg.id, parsed.series_name,
                        parsed.season, parsed.episode, parsed.quality,
                    )
                    new_count += 1
                    continue

                series_id = db.get_or_create_series(
                    parsed.series_name, parsed.display_name
                )
                episode_id = db.insert_episode(
                    channel=channel,
                    msg_id=msg.id,
                    series_id=series_id,
                    season=parsed.season,
                    episode=parsed.episode,
                    file_name=fname,
                    file_size=getattr(msg.file, "size", None),
                    mime_type=getattr(msg.file, "mime_type", None),
                    duration=getattr(msg.file, "duration", None),
                    quality=parsed.quality,
                    caption=caption[:1024],
                    posted_at=msg.date,
                )
                strm_path = strm.write_strm(
                    series_name=parsed.series_name,
                    season=parsed.season,
                    episode=parsed.episode,
                    episode_id=episode_id,
                    media_root=Path(cfg.paths.media_root),
                    proxy_url=f"http://{cfg.proxy.host}:{cfg.proxy.port}",
                )
                db.update_strm_path(episode_id, strm_path)
                new_count += 1
                log.info(
                    "indexed channel=%s msg=%s ep_id=%s S%02dE%02d strm=%s",
                    channel, msg.id, episode_id,
                    parsed.season, parsed.episode, strm_path,
                )

            except FloodWaitError as exc:
                log.warning(
                    "FloodWait %ss on channel=%s; sleeping then resuming",
                    exc.seconds, channel,
                )
                await asyncio.sleep(exc.seconds + 1)
            except Exception as exc:  # noqa: BLE001
                log.exception(
                    "Indexer error channel=%s msg=%s: %s",
                    channel, getattr(msg, "id", "?"), exc,
                )

    except FloodWaitError as exc:
        log.warning("FloodWait %ss at iter level; aborting this channel",
                    exc.seconds)
        await asyncio.sleep(exc.seconds + 1)
    except (UsernameNotOccupiedError, UsernameInvalidError):
        log.error(
            "Channel @%s does not exist on Telegram. "
            "Run `python -m tg_anime.indexer --list-dialogs` to see the "
            "real usernames of channels you've joined.",
            channel,
        )
        return 0
    except ChannelPrivateError:
        log.error(
            "Channel @%s is private or you have not joined it. "
            "Open it in your Telegram client and join first.",
            channel,
        )
        return 0
    except ValueError as exc:
        # Telethon raises plain ValueError when get_input_entity can't resolve
        # an unknown username — re-surface as a friendly hint.
        log.error(
            "Cannot resolve channel @%s (%s). "
            "Run `python -m tg_anime.indexer --list-dialogs` to find the "
            "correct @username.",
            channel, exc,
        )
        return 0

    if not dry_run and new_count > 0 and cfg.emby.enabled:
        await emby.trigger_scan(cfg.emby.url, cfg.emby.api_key)

    log.info("Done channel=%s new=%d", channel, new_count)
    return new_count


async def list_dialogs(*, cfg=None, limit: int = 200) -> list[dict]:
    """Return user-joined channels / chats / groups with their @username.

    Used by the ``--list-dialogs`` CLI to help users discover the real
    username of channels they're subscribed to.
    """
    cfg = cfg or load_config()
    client = await get_client(cfg)
    out: list[dict] = []
    async for dialog in client.iter_dialogs(limit=limit):
        ent = dialog.entity
        username = getattr(ent, "username", None)
        out.append({
            "title": dialog.name,
            "username": username,
            "id": getattr(ent, "id", None),
            "is_channel": bool(getattr(ent, "broadcast", False)),
            "is_group": bool(getattr(ent, "megagroup", False)),
        })
    return out


async def run(*, cfg=None, dry_run: bool = False) -> dict[str, int]:
    cfg = cfg or load_config()
    if not dry_run:
        db.init(cfg.paths.db_path)
    out: dict[str, int] = {}
    for ch in cfg.channels:
        try:
            out[ch] = await index_channel(ch, cfg=cfg, dry_run=dry_run)
        except Exception as exc:  # noqa: BLE001
            log.exception("Channel %s failed: %s", ch, exc)
            out[ch] = 0
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _build_argparser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Scan TG anime channels into DB + .strm")
    p.add_argument("--channel", help="Scan only this channel (else all in config)")
    p.add_argument("--limit", type=int, default=None,
                   help="Max messages to scan (overrides config)")
    p.add_argument("--dry-run", action="store_true",
                   help="Parse and log only — no DB writes, no .strm")
    p.add_argument("--list-dialogs", action="store_true",
                   help="List your joined channels + @usernames, then exit")
    p.add_argument("--dialogs-limit", type=int, default=200,
                   help="How many dialogs to scan for --list-dialogs")
    return p


def _print_dialogs_table(rows: list[dict]) -> None:
    # Sort: channels first, then groups, then DMs; alphabetical within each.
    def _key(r: dict) -> tuple[int, str]:
        bucket = 0 if r["is_channel"] else (1 if r["is_group"] else 2)
        return bucket, (r["title"] or "").lower()

    rows = sorted(rows, key=_key)
    print(f"{'KIND':<8} {'@USERNAME':<32} {'TITLE'}")
    print("-" * 80)
    for r in rows:
        kind = "channel" if r["is_channel"] else ("group" if r["is_group"] else "dm")
        uname = f"@{r['username']}" if r["username"] else "(no @username)"
        title = r["title"] or ""
        print(f"{kind:<8} {uname:<32} {title}")
    print("-" * 80)
    print(f"{len(rows)} dialog(s). Use the value in @USERNAME (without @) "
          f"as --channel argument.")


def _main(argv: list[str] | None = None) -> None:
    args = _build_argparser().parse_args(argv)
    cfg = load_config()
    logging.basicConfig(
        level=getattr(logging, cfg.logging.level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if args.list_dialogs:
        rows = asyncio.run(list_dialogs(cfg=cfg, limit=args.dialogs_limit))
        _print_dialogs_table(rows)
        return

    if not args.dry_run:
        db.init(cfg.paths.db_path)

    if args.channel:
        result = asyncio.run(index_channel(
            args.channel, limit=args.limit, dry_run=args.dry_run, cfg=cfg,
        ))
        print(json.dumps({args.channel: result}, ensure_ascii=False))
    else:
        result = asyncio.run(run(cfg=cfg, dry_run=args.dry_run))
        print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    _main()
