"""Minimal end-to-end demo: search.acgn.es → parse → group by episode → play.

Usage::

    # 1. Make sure ``python -m tg_anime`` is running in another shell.
    # 2. Then::
    python -m tg_anime.demo_acgn "葬送的芙莉莲"
    python -m tg_anime.demo_acgn "葬送的芙莉莲" --limit 30
    python -m tg_anime.demo_acgn "葬送的芙莉莲" --episode 26   # filter to one ep

Output: episodes grouped (E01 / E02 / ...), each with all sources + local
proxy URLs. Paste any URL into PotPlayer / VLC.
"""
from __future__ import annotations

import argparse
import sys
import urllib.parse
import urllib.request
import json
import re
from collections import defaultdict

from .config import load_config
from .parser import parse_filename, extract_quality

ACGN_SEARCH_URL = "https://search.acgn.es/api/"
TME_LINK_RE = re.compile(r"^https?://t\.me/(?P<ch>[^/]+)/(?P<id>\d+)")

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)


# acgn.es caps page size at 24; larger values are rejected with HTTP 400.
ACGN_MAX_PAGE_SIZE = 24


def search_acgn(word: str, limit: int = 24) -> list[dict]:
    """Call search.acgn.es and return raw hit dicts.

    Pages internally when ``limit > 24`` since the API caps page size at 24.
    """
    out: list[dict] = []
    remaining = max(1, int(limit))
    page = 0
    while remaining > 0:
        page_size = min(remaining, ACGN_MAX_PAGE_SIZE)
        qs = urllib.parse.urlencode({
            "cid": 0, "page": page, "limit": page_size,
            "word": word, "sort": "time", "file_suffix": "",
        })
        req = urllib.request.Request(
            f"{ACGN_SEARCH_URL}?{qs}",
            headers={
                "User-Agent": _UA,
                "Accept": "application/json",
                "Referer": "https://search.acgn.es/",
            },
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        if body.get("code") != 0:
            raise RuntimeError(f"acgn error: {body}")
        data = body.get("data") or []
        if not data:
            break
        out.extend(data)
        remaining -= len(data)
        page += 1
        if len(data) < page_size:
            break
    return out[: int(limit)]


def parse_link(link: str) -> tuple[str, int] | None:
    """Extract ``(channel, msg_id)`` from a ``t.me/<channel>/<msg_id>`` URL."""
    m = TME_LINK_RE.match(link or "")
    if not m:
        return None
    return m.group("ch"), int(m.group("id"))


# Pipe-delimited captions seen in NEP.Anime / similar channels:
#   "<Group> | <Title CN/EN [#tag]> | <ep>v<n>? | <codec res> | <lang>"
# Used as a fallback when the v1 parser can't find an episode.
_PIPE_EPISODE_RE = re.compile(r"^(?P<ep>\d{1,3})(?:v\d+)?$")


def extract_meta(text: str) -> tuple[int | None, list[str], str | None]:
    """Return ``(episode, quality_tags, group)`` from a caption/filename.

    Falls back to a pipe-delimited heuristic if the v1 parser can't match.
    """
    parsed = parse_filename(text)
    if parsed and parsed.episode is not None:
        return parsed.episode, list(parsed.quality), parsed.group

    parts = [p.strip() for p in (text or "").split("|")]
    if len(parts) >= 3:
        group = parts[0] or None
        for piece in parts[1:]:
            m = _PIPE_EPISODE_RE.match(piece)
            if m:
                return int(m.group("ep")), extract_quality(text), group
    return None, extract_quality(text), None


def _fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="acgn.es → local proxy demo")
    p.add_argument("query", help="anime title to search for")
    p.add_argument("--limit", type=int, default=24)
    p.add_argument("--episode", type=int,
                   help="only show this episode (e.g. 26)")
    args = p.parse_args(argv)

    cfg = load_config()
    proxy_base = f"http://{cfg.proxy.host}:{int(cfg.proxy.port)}"

    print(f"Searching acgn.es for: {args.query!r}")
    hits = search_acgn(args.query, limit=args.limit)
    if not hits:
        print("No hits.")
        return 1

    episodes: dict[int, list[dict]] = defaultdict(list)
    unparsed: list[dict] = []
    seen: set[tuple[str, int]] = set()
    for h in hits:
        pair = parse_link(h.get("link", ""))
        if not pair or pair in seen:
            continue
        seen.add(pair)
        ep, quality, group = extract_meta(h.get("text") or "")
        item = {
            "channel": pair[0],
            "msg_id": pair[1],
            "size": int(h.get("size") or 0),
            "suffix": h.get("file_suffix") or "?",
            "channel_name": h.get("channel_name") or "?",
            "text": (h.get("text") or "").replace("\n", " "),
            "quality": quality,
            "group": group,
        }
        if ep is None:
            unparsed.append(item)
        else:
            if args.episode is not None and ep != args.episode:
                continue
            episodes[ep].append(item)

    print(f"Got {len(hits)} hit(s)."
          f" Parsed: {sum(len(v) for v in episodes.values())},"
          f" unparsed: {len(unparsed)}")

    if not episodes:
        print("\nNothing matched the episode filter." if args.episode else
              "\nNo episode numbers extracted — see unparsed list below.")
    else:
        print("\nEpisodes available:")
        for ep in sorted(episodes):
            srcs = episodes[ep]
            print(f"  E{ep:02d}  ({len(srcs)} source(s))")
            for s in srcs:
                tags = " ".join(s["quality"]) or "?"
                group = s["group"] or "?"
                url = f"{proxy_base}/by_link/{s['channel']}/{s['msg_id']}"
                print(f"      [{group} | {tags} | {_fmt_size(s['size'])}]")
                print(f"      {url}")

    if unparsed:
        print(f"\nUnparsed hits ({len(unparsed)}):")
        for s in unparsed[:5]:
            print(f"  {s['channel_name']}: {s['text'][:90]}")

    if episodes:
        first_ep = sorted(episodes)[0]
        first_src = episodes[first_ep][0]
        print(f"\nPick one URL above and open in PotPlayer / VLC.")
        print(f"Example: E{first_ep:02d} →"
              f" {proxy_base}/by_link/{first_src['channel']}/{first_src['msg_id']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
