"""Read-only diagnostic: scan a TG channel, parse messages, print a report.

This module does **not** touch the database, generate ``.strm`` files, or
modify any indexer state. It exists to answer one question:

    *"If we built a demand-driven 'click → search TG → play' flow,
    would the current parser group messages into shows reliably?"*

Output sections:
    1. Coverage stats         — total / video / parsed / unparseable
    2. Top N series by episodes — see whether episodes cluster correctly
    3. Encoder prefix analysis — count of '<encoder> | ' style prefixes
    4. Unparseable samples    — the patterns we missed
    5. Merge potential        — shows that would collapse if we strip prefix

CLI::

    python -m tg_anime.identify --channel AnimeNep --limit 500
    python -m tg_anime.identify --channel AnimeNep --limit 200 --json out.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from telethon.errors import (
    ChannelPrivateError,
    UsernameInvalidError,
    UsernameNotOccupiedError,
)

from .config import load_config
from .parser import parse_filename
from .tg_client import get_client

log = logging.getLogger(__name__)


@dataclass
class Stats:
    total: int = 0
    videos: int = 0
    parsed: int = 0
    unparseable_samples: list[tuple[int, str]] = field(default_factory=list)


@dataclass
class SeriesAggregate:
    series_name: str
    episodes: list[tuple[int, int]] = field(default_factory=list)
    sample_filenames: list[str] = field(default_factory=list)
    msg_ids: list[int] = field(default_factory=list)
    qualities: Counter = field(default_factory=Counter)


_ENCODER_PREFIX_RE = re.compile(r"^(?P<head>.{2,40}?)\s*[_|]\s+(?P<tail>.+)$")


def _is_video(msg, prefixes) -> bool:
    if not msg.file or not msg.file.mime_type:
        return False
    return any(msg.file.mime_type.startswith(p) for p in prefixes)


def _split_encoder_prefix(series_name: str) -> tuple[str | None, str]:
    """Return ``(encoder_or_None, canonical_title)``.

    If a leading ``<head> | <tail>`` or ``<head> _ <tail>`` is detected, the
    head is the candidate encoder and the tail is the canonical title.
    """
    m = _ENCODER_PREFIX_RE.match(series_name)
    if not m:
        return None, series_name
    head = m.group("head").strip()
    tail = m.group("tail").strip()
    # Sanity: head shouldn't itself look like a numeric / episode marker.
    if re.search(r"\b\d{1,3}\b", head) or "[" in head:
        return None, series_name
    return head, tail


async def analyze_channel(
    channel: str, *, limit: int = 500, cfg=None
) -> tuple[Stats, dict[str, SeriesAggregate], Counter] | None:
    """Scan ``limit`` recent messages in ``channel``; return aggregates.

    Returns ``None`` if the channel can't be accessed.
    """
    cfg = cfg or load_config()
    client = await get_client(cfg)
    prefixes = list(cfg.indexer.video_mime_prefixes)

    stats = Stats()
    series_map: dict[str, SeriesAggregate] = {}
    encoder_counts: Counter = Counter()

    log.info("Analyzing channel=%s limit=%s", channel, limit)

    try:
        async for msg in client.iter_messages(channel, limit=limit):
            stats.total += 1
            if not _is_video(msg, prefixes):
                continue
            stats.videos += 1

            fname = msg.file.name if msg.file else ""
            caption = msg.text or ""
            parsed = parse_filename(fname) or parse_filename(caption)
            if parsed is None:
                if len(stats.unparseable_samples) < 20:
                    sample = fname or caption[:100]
                    stats.unparseable_samples.append((msg.id, sample))
                continue

            stats.parsed += 1
            agg = series_map.setdefault(
                parsed.series_name, SeriesAggregate(parsed.series_name)
            )
            agg.episodes.append((parsed.season, parsed.episode))
            agg.msg_ids.append(msg.id)
            if len(agg.sample_filenames) < 3:
                agg.sample_filenames.append(fname or caption[:80])
            for q in parsed.quality:
                agg.qualities[q] += 1

            encoder, _ = _split_encoder_prefix(parsed.series_name)
            if encoder:
                encoder_counts[encoder] += 1
    except (UsernameNotOccupiedError, UsernameInvalidError):
        log.error("Channel @%s does not exist on Telegram.", channel)
        return None
    except ChannelPrivateError:
        log.error("Channel @%s is private or you have not joined it.", channel)
        return None
    except ValueError as exc:
        log.error("Cannot resolve channel @%s (%s).", channel, exc)
        return None

    return stats, series_map, encoder_counts


def _format_report(
    channel: str,
    stats: Stats,
    series_map: dict[str, SeriesAggregate],
    encoder_counts: Counter,
) -> str:
    lines: list[str] = []
    lines.append("")
    lines.append("=" * 90)
    lines.append(f"Channel: @{channel}")
    lines.append("=" * 90)
    lines.append(f"Total messages scanned: {stats.total}")
    lines.append(f"Videos detected:        {stats.videos}")
    if stats.videos:
        rate = stats.parsed / stats.videos * 100
        lines.append(f"Parsed successfully:    {stats.parsed} ({rate:.1f}%)")
    lines.append(f"Unparseable:            {stats.videos - stats.parsed}")
    lines.append(f"Unique series detected: {len(series_map)}")

    lines.append("")
    lines.append("-- Top 25 series by episode count " + "-" * 56)
    lines.append(f"{'EPS':<5} {'RANGE':<10} {'QUALITY':<30} SERIES")
    lines.append("-" * 90)
    sorted_series = sorted(
        series_map.values(), key=lambda s: len(s.episodes), reverse=True
    )
    for agg in sorted_series[:25]:
        eps = sorted(e[1] for e in agg.episodes)
        rng = f"{min(eps):02d}-{max(eps):02d}" if eps else "—"
        top_q = ",".join(q for q, _ in agg.qualities.most_common(3))
        name = agg.series_name
        if len(name) > 65:
            name = name[:62] + "..."
        lines.append(
            f"{len(agg.episodes):<5} {rng:<10} {top_q:<30} {name}"
        )

    if encoder_counts:
        lines.append("")
        lines.append("-- Encoder-prefix distribution (top 10) " + "-" * 50)
        lines.append(
            "These episodes have a leading '<head> | <tail>' or '<head> _ <tail>'"
        )
        lines.append(
            "prefix. If we stripped the prefix during parse, the related shows"
        )
        lines.append("would merge across encoders.")
        lines.append(f"{'EPS':<5} ENCODER PREFIX")
        lines.append("-" * 60)
        for prefix, count in encoder_counts.most_common(10):
            lines.append(f"{count:<5} {prefix}")

    if stats.unparseable_samples:
        lines.append("")
        lines.append("-- Unparseable samples (up to 10) " + "-" * 50)
        for mid, txt in stats.unparseable_samples[:10]:
            txt_short = txt[:110]
            lines.append(f"  msg={mid:<8}  {txt_short}")

    # Merge potential — group all distinct series_name values by their
    # canonical title (the part after the encoder prefix).
    canonical_to_names: dict[str, list[str]] = defaultdict(list)
    for name in series_map:
        _, canonical = _split_encoder_prefix(name)
        canonical_to_names[canonical].append(name)
    mergeable = [
        (canon, names) for canon, names in canonical_to_names.items()
        if len(names) >= 2
    ]
    mergeable.sort(key=lambda x: sum(len(series_map[n].episodes) for n in x[1]),
                   reverse=True)

    lines.append("")
    lines.append(
        "-- Merge potential: shows currently split across encoders "
        + "-" * 33
    )
    if mergeable:
        lines.append(f"Found {len(mergeable)} canonical title(s) that would merge:")
        for canonical, names in mergeable[:15]:
            total_eps = sum(len(series_map[n].episodes) for n in names)
            canon_short = canonical[:70]
            lines.append(f"  -> {canon_short}  ({total_eps} eps total across {len(names)} variants)")
            for n in sorted(names):
                ep_count = len(series_map[n].episodes)
                short = n if len(n) <= 85 else n[:82] + "..."
                lines.append(f"        {ep_count:>3} eps  {short}")
    else:
        lines.append("  (no obvious split-across-encoders cases in this sample)")

    lines.append("")
    return "\n".join(lines)


def _to_json(
    stats: Stats,
    series_map: dict[str, SeriesAggregate],
    encoder_counts: Counter,
) -> dict:
    return {
        "stats": {
            "total": stats.total,
            "videos": stats.videos,
            "parsed": stats.parsed,
            "unparseable": stats.videos - stats.parsed,
        },
        "series": [
            {
                "series_name": agg.series_name,
                "episodes": [list(e) for e in agg.episodes],
                "samples": agg.sample_filenames,
                "qualities": dict(agg.qualities),
            }
            for agg in sorted(
                series_map.values(), key=lambda s: len(s.episodes), reverse=True
            )
        ],
        "encoder_counts": dict(encoder_counts.most_common()),
        "unparseable_samples": stats.unparseable_samples,
    }


def _build_argparser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Read-only TG channel parser diagnostic (no DB / .strm writes)"
    )
    p.add_argument("--channel", required=True, help="TG username, without @")
    p.add_argument("--limit", type=int, default=500,
                   help="Max messages to scan (default 500)")
    p.add_argument("--json", dest="json_path", default=None,
                   help="Also dump full structured result to this JSON file")
    return p


def _main(argv: list[str] | None = None) -> None:
    args = _build_argparser().parse_args(argv)
    cfg = load_config()
    logging.basicConfig(
        level=getattr(logging, cfg.logging.level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    result = asyncio.run(
        analyze_channel(args.channel, limit=args.limit, cfg=cfg)
    )
    if result is None:
        raise SystemExit(2)

    stats, series_map, encoder_counts = result
    print(_format_report(args.channel, stats, series_map, encoder_counts))

    if args.json_path:
        payload = _to_json(stats, series_map, encoder_counts)
        with open(args.json_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print(f"\nFull JSON written to {args.json_path}")


if __name__ == "__main__":
    _main()
