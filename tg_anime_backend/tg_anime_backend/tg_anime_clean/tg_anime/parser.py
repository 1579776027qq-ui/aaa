"""Filename / caption → ParsedEpisode.

Implements the three patterns from the spec (Section 6):
  A. Bracketed group format:  ``[Group] Title - 01 [WebRip 1080p ...]``
  B. Chinese 第 N 季 / 第 N 集 / 第 N 话
  C. Fallback S01E01

Returns ``None`` when nothing matches so the indexer can skip the message.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable


@dataclass
class ParsedEpisode:
    series_name: str          # Normalized series title (used as series.name)
    display_name: str         # Friendly display name
    episode: int              # Episode number (required; if unknown we skip)
    season: int = 1
    quality: list[str] = field(default_factory=list)
    group: str | None = None  # Sub group name, if any


# ---------------------------------------------------------------------------
# Regex patterns
# ---------------------------------------------------------------------------

# Pattern A — Bracketed group / dash + episode number.
#
# Examples:
#   [LoliHouse] Yomi no Tsugai - 07 [WebRip 1080p HEVC-10bit AAC ASSx2].mkv
#   [喵萌奶茶屋&LoliHouse] Title - S02E01 [1080p].mkv
#   [LoliHouse] Some Show - 12v2 [BDRip 1080p].mkv
# `\d{1,4}` lets us pick up 1000+ episode shows (Conan, One Piece, Crayon
# Shin-chan); the trailing lookahead keeps us from chewing into the
# resolution tag ("... - 1080p ..." doesn't match because "p" follows).
GROUP_BRACKET = re.compile(
    r"^\[(?P<group>[^\]]+)\]\s*"
    r"(?P<series>.+?)\s*-\s*"
    r"(?:S(?P<season>\d{1,2})E)?(?P<episode>\d{1,4})(?:v\d+)?"
    r"(?=\s|\[|$)",
    re.IGNORECASE,
)

# Pattern A' — No leading bracket group, but still ``Title - 01 [tags]``.
DASH_EPISODE = re.compile(
    r"^(?P<series>.+?)\s*-\s*"
    r"(?:S(?P<season>\d{1,2})E)?(?P<episode>\d{1,4})(?:v\d+)?"
    r"(?=\s|\[|$)",
    re.IGNORECASE,
)

# Pattern B — Chinese season / episode markers.
CN_SEASON = re.compile(r"第\s*([一二三四五六七八九十百零\d]+)\s*[季期]")
CN_EPISODE = re.compile(r"第\s*(\d{1,4})\s*[集话話]")
# Pattern B' — "NN集" / "NN话" without the 第 prefix (织梦字幕组 style:
#   "织梦字幕组 | 间谍过家家 #spyfamily | 14集 | AVC | ..."
# Negative lookbehind on 第 keeps the existing CN_EPISODE pattern
# authoritative when it matches; negative lookbehind on digit avoids
# splitting things like "1014集" into episode 14.
CN_EPISODE_LOOSE = re.compile(r"(?<![第\d])(\d{1,4})\s*[集话話](?!\w)")

# Pattern C — Plain S01E01 fallback.
SXXEXX = re.compile(r"S(?P<season>\d{1,2})E(?P<episode>\d{1,4})", re.IGNORECASE)

# Pattern D — "(EP N)" or "（EP N）" anywhere (Baha / B-Global / ABEMA / CR releases).
# Half-width and full-width parens, optional spaces around the number.
EP_PAREN = re.compile(
    r"[（(]\s*EP\s*(?P<episode>\d{1,4})(?:v\d+)?\s*[）)]",
    re.IGNORECASE,
)

# Pattern D' — "Episode.NN" / "Episode NN" anywhere (e.g. "巨人族の花嫁オンエア版　
# Episode.07　厄災の夜"). Half/full-width spaces accepted.
EPISODE_DOT = re.compile(
    r"Episode[.\s\u3000]+(?P<episode>\d{1,4})(?:v\d+)?(?=[\s\u3000\[|]|$)",
    re.IGNORECASE,
)

# Pattern E — trailing "<NN>TVRIP" with no space (e.g. "62TVRIP").
TVRIP_EP = re.compile(r"(?<![\d.])(?P<episode>\d{1,4})TVRIP\b", re.IGNORECASE)

# Pattern E' — number glued directly to a source/codec tag (NEO·QSW style:
#   "NEO·QSW |グランベルム #granbelm プリンセプスのふたり 02WEBRIP 1080P")
# The lookbehind (?<!\d) keeps us from chewing into a longer number, and
# the lookahead deliberately excludes resolution-only tokens ("720P",
# "1080P") so they don't self-trigger.
QUALITY_GLUE_EP = re.compile(
    r"(?<!\d)(?P<episode>\d{1,4})(?:v\d+)?"
    r"(?=(?:WEBRIP|WEB-?DL|BDRIP|BLURAY|TVRIP|HEVC|AVC|X26[45]|H\.?26[45]|REMUX|UHD))",
    re.IGNORECASE,
)

# Pattern F — "#hashtag  NN" then space/pipe/end (Yumezukuri / orion-origin style).
# Optional "S<n> " prefix in front of the episode so we match
# "Jujutsu Kaisen #jtkaise S2  31" too.
HASHTAG_EP = re.compile(
    r"#\S+\s+(?:S\d{1,2}\s+)?(?P<episode>\d{1,4})(?:v\d+)?(?=\s|\||$)"
)
# Pattern F' — "#NN" used directly as the episode marker (ミチコとハッチン
# style: "ミチコとハッチン #15 「いたずらにグラフティ」", 名探偵コナン#978「対岸の事件」).
# Capped at 3 digits to avoid colliding with 4-digit hashtag-as-year
# style. Lookbehind uses an ASCII-only character class so CJK text
# preceding the hashtag (e.g. "コナン#978") still matches — `\w` in
# Python regex matches CJK by default and would block these cases.
HASHTAG_NUM_EP = re.compile(
    r"(?<![A-Za-z0-9_#])#(?P<episode>\d{1,3})(?:v\d+)?"
    r"(?=[\s|\u3000\[\u300c\u300e]|$)"
)

# Pipe segment regexes. A pipe-separated caption like
#   "OPFansMaplesnow | one_piece 海贼王 | 1064 | chs | x264_aac | 720p"
# encodes the episode as a bare number segment.
PIPE_EPISODE = re.compile(r"^(?:S\d{1,2}\s+)?(\d{1,4})(?:v\d+)?$", re.IGNORECASE)
# OVA / SP / PV / OP / ED specials in pipe segments — keep them as episodes
# so they show up alongside the regular run.
PIPE_OVA = re.compile(r"^(?:OVA|SP|PV|ED|OP|NCED|NCOP)\s*(\d{1,4})$", re.IGNORECASE)
# Pipe segment with title + trailing episode number (Sakurato / 梦蓝 / NaN-Raws
# style: "梦蓝字幕组 Crayonshinchan 蜡笔小新 1086 | 2021.06.12 | HEVC ..."
# or "Sakurato | ...Season 2  12 | AVC-8bit ..."). Greedy `.*\s` backtracks
# to the last whitespace before the trailing digits, optional v\d revision
# tag, optional END/完/完结 / language-tag suffix. Reject 1900-2099 to avoid
# year-as-episode confusion (see ``_looks_like_year``).
#
# The optional suffix also includes common language stamps (CHS/CHT/...)
# that some groups glue to the episode ("... 11 CHS | 1080P"), and the
# "12END" no-space variant (Nekomoe kissaten).
PIPE_TITLE_EPISODE = re.compile(
    r"^"
    r"(?:.*\s)?"
    r"(?:(?P<special>OVA|SP|PV|ED|OP|NCED|NCOP)\s*)?"
    r"(?P<episode>\d{1,4})(?:v\d+)?"
    # Optional END/FIN marker ("12 END", "12END"), then an optional
    # language stamp ("12 END CHT", "12ENDCHT"). Both are independently
    # optional so plain "12" still matches.
    r"(?:\s*(?:END|FIN|完|完結|完结|完版))?"
    r"(?:\s*(?:CHS|CHT|JPSC|BIG5|GB))?"
    r"\s*$",
    re.IGNORECASE,
)

# Pipe segment with "<title> NN <resolution>" (TOC style:
#   "TOC | 吸吸吸吸吸血鬼 04  1080P | AVC AAC | CHT | MP4").
# Anchored to known resolution tokens so we don't false-positive on
# things like "1280X720" or random 3-4 digit runs.
PIPE_RESOLUTION_EPISODE = re.compile(
    r"(?:^|\s)(?P<episode>\d{1,4})(?:v\d+)?\s+(?:2160|1080|720|480)[pP]\b"
)

# Pattern G — "NN_<subtitle>" (zhong ken 中肯字幕組 style:
#   "zhong ken 中肯字幕組  03_激戦！ヘラクレスファクトリー！")
# Cap to 3 digits; underscore-prefixed numbers are typically chapter
# numbers, not 1000+ episode IDs.
UNDERSCORE_EP = re.compile(
    r"(?:^|[\s|])(?P<episode>\d{1,3})_(?=\S)"
)

# Pattern H — dot-separated SxxExx-without-S (Chainsaw Man scene-release
# style: "チェンソーマン.Chainsaw.Man.2022.E05.1080P.x265.AAC-CHS"). Bare
# "E05" without a leading season; lookbehind keeps us off words like
# "Episode", "END", "EP".
DOT_E_EPISODE = re.compile(
    r"(?<![A-Za-z\d])E(?P<episode>\d{1,4})(?![A-Za-z\d])",
)

# Quality keywords (case-insensitive, longest-first to avoid partial overlap).
QUALITY_KEYWORDS: tuple[str, ...] = (
    "2160p", "1080p", "720p", "480p",
    "4K", "UHD", "HDR10", "HDR", "Dolby Vision", "DV",
    "REMUX", "BDRip", "WebRip", "WEB-DL", "BluRay", "BD",
    "HEVC", "H.265", "H265", "x265", "H.264", "x264", "AV1",
    "AAC", "FLAC", "Opus", "Atmos", "DDP",
    "CHS", "CHT", "JPSC", "BIG5", "GB",
)

# Tokens we want stripped from the *series* name (but allowed in display_name).
TRAILING_NOISE = re.compile(
    r"\s*\[[^\]]*\]\s*$"   # trailing [tags]
    r"|\s*\([^)]*\)\s*$"   # trailing (tags)
)

# Common file extensions we strip up-front.
KNOWN_EXTS = (".mkv", ".mp4", ".ts", ".m2ts", ".avi", ".mov", ".webm", ".flv")

CN_NUM_MAP = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _cn_to_int(s: str) -> int | None:
    """Tiny converter for season numbers like '四', '十二', '二十'."""
    if s.isdigit():
        return int(s)
    # Handle "十", "十一", "二十", "二十一", "十二" forms.
    if "十" not in s:
        # Single chars only.
        if len(s) == 1 and s in CN_NUM_MAP:
            return CN_NUM_MAP[s]
        return None
    parts = s.split("十", 1)
    head, tail = parts[0], parts[1]
    tens = CN_NUM_MAP.get(head, 1) if head else 1
    ones = CN_NUM_MAP.get(tail, 0) if tail else 0
    return tens * 10 + ones


def extract_quality(text: str) -> list[str]:
    """Return a de-duplicated list of recognized quality tags."""
    if not text:
        return []
    upper = text.upper()
    out: list[str] = []
    seen: set[str] = set()
    for kw in QUALITY_KEYWORDS:
        if kw.upper() in upper and kw not in seen:
            out.append(kw)
            seen.add(kw)
    return out


def _strip_ext(name: str) -> str:
    low = name.lower()
    for ext in KNOWN_EXTS:
        if low.endswith(ext):
            return name[: -len(ext)]
    return name


def _normalize(name: str) -> str:
    """Trim, collapse whitespace, fullwidth → halfwidth space."""
    name = name.replace("\u3000", " ")
    name = re.sub(r"\s+", " ", name).strip()
    return name


def _clean_series(series: str) -> str:
    """Drop trailing [..]/(..) tags from a series candidate."""
    prev = None
    while prev != series:
        prev = series
        series = TRAILING_NOISE.sub("", series).strip()
    return series


def _looks_like_year(n: int) -> bool:
    """Heuristic: 1900-2099 is much more likely a release year than an
    episode number for any anime made in the last century. Long-running
    shows max out around Sazae-san's ~8000 episodes, well clear of years.
    """
    return 1900 <= n <= 2099


def parse_filename(text: str) -> ParsedEpisode | None:
    """Parse a filename or caption into a :class:`ParsedEpisode`.

    Returns ``None`` if the input doesn't yield a recognizable episode
    number — the caller should log a WARN and skip.
    """
    if not text:
        return None
    raw = _normalize(_strip_ext(text))

    # Pattern A — leading bracketed group.
    m = GROUP_BRACKET.match(raw)
    if m:
        return _build_from_match(raw, m, has_group=True)

    # Pattern A' — dash + episode without leading group.
    m = DASH_EPISODE.match(raw)
    if m:
        return _build_from_match(raw, m, has_group=False)

    # Pattern C — anywhere SxxExx.
    m = SXXEXX.search(raw)
    if m:
        season = int(m.group("season"))
        episode = int(m.group("episode"))
        series = raw[: m.start()].strip(" -._")
        series = _clean_series(series) or raw
        return ParsedEpisode(
            series_name=series,
            display_name=series,
            season=season,
            episode=episode,
            quality=extract_quality(raw),
        )

    # Pattern D — "(EP NN)" / "（EP NN）". Very common on Baha / B-Global / ABEMA / CR.
    m = EP_PAREN.search(raw)
    if m:
        episode = int(m.group("episode"))
        series = raw[: m.start()].strip(" -._")
        series = _clean_series(series) or raw
        return ParsedEpisode(
            series_name=series,
            display_name=series,
            episode=episode,
            quality=extract_quality(raw),
        )

    # Pattern D' — "Episode.NN" / "Episode NN" anywhere.
    m = EPISODE_DOT.search(raw)
    if m:
        episode = int(m.group("episode"))
        series = raw[: m.start()].strip(" -._\u3000")
        series = _clean_series(series) or raw
        return ParsedEpisode(
            series_name=series,
            display_name=series,
            episode=episode,
            quality=extract_quality(raw),
        )

    # Pattern E — trailing "<NN>TVRIP".
    m = TVRIP_EP.search(raw)
    if m:
        episode = int(m.group("episode"))
        series = raw[: m.start()].strip(" -._")
        series = _clean_series(series) or raw
        return ParsedEpisode(
            series_name=series,
            display_name=series,
            episode=episode,
            quality=extract_quality(raw),
        )

    # Pattern F — "#tag  NN" followed by pipe / EOL.
    m = HASHTAG_EP.search(raw)
    if m:
        episode = int(m.group("episode"))
        series = raw[: m.start()].strip(" -._|")
        series = _clean_series(series) or raw
        # First pipe-segment, if any, is usually the encoder/group name.
        group = None
        if "|" in series:
            head = series.split("|", 1)[0].strip()
            if 1 <= len(head) <= 40 and not re.search(r"\d{2,}", head):
                group = head
        return ParsedEpisode(
            series_name=series,
            display_name=series,
            episode=episode,
            quality=extract_quality(raw),
            group=group,
        )

    # Pipe-segment fallback. Two passes:
    #   1. Bare-number / OVA-prefix segment: "... | 12 | ...", "... | OVA 3 | ..."
    #   2. Title-with-trailing-number segment: "... | Title 12 | ...",
    #      "... | Title 12 END | ...", "梦蓝 蜡笔小新 1086 | 2021... | ...",
    #      or even a single-segment caption with no pipes at all
    #      ("190830アニゲー☆イレブン! 201 (BS11 1280x720 ...)").
    parts = [p.strip() for p in raw.split("|")]
    if len(parts) >= 2:
        for p in parts[1:]:
            m = PIPE_EPISODE.match(p) or PIPE_OVA.match(p)
            if m:
                episode = int(m.group(1))
                if _looks_like_year(episode):
                    continue
                series = parts[1] if len(parts) > 1 else parts[0]
                group = parts[0] or None
                return ParsedEpisode(
                    series_name=_clean_series(series) or raw,
                    display_name=_clean_series(series) or raw,
                    episode=episode,
                    quality=extract_quality(raw),
                    group=group,
                )

    # Pass 2 runs even on single-segment captions (no `|`). Scan EVERY
    # segment (including parts[0]) because some groups omit the leading
    # "<Group> |" prefix and put title + episode in the very first segment.
    for idx, p in enumerate(parts):
        m = PIPE_TITLE_EPISODE.match(p)
        if not m:
            continue
        episode = int(m.group("episode"))
        if _looks_like_year(episode):
            continue
        series = parts[1] if len(parts) > 1 else parts[0]
        # Strip the trailing " NN" off the title-bearing segment so the
        # cleaned series name doesn't have the episode glued to its end.
        cleaned_title_seg = p[: m.start("episode")].rstrip(" \u3000-_・")
        if cleaned_title_seg and idx <= 1:
            series = cleaned_title_seg
        group = parts[0] if (idx > 0 and len(parts) > 1) else None
        return ParsedEpisode(
            series_name=_clean_series(series) or raw,
            display_name=_clean_series(series) or raw,
            episode=episode,
            quality=extract_quality(raw),
            group=group,
        )

    # Pattern B — Chinese season + episode.
    ep_m = CN_EPISODE.search(raw)
    if ep_m:
        episode = int(ep_m.group(1))
        # Strip the matched "第N集/话" out of the series candidate.
        series = (raw[: ep_m.start()] + raw[ep_m.end():]).strip(" -.")
        season = 1
        season_m = CN_SEASON.search(series)
        if season_m:
            n = _cn_to_int(season_m.group(1))
            if n:
                season = n
        series = _clean_series(series) or raw
        return ParsedEpisode(
            series_name=series,
            display_name=series,
            season=season,
            episode=episode,
            quality=extract_quality(raw),
        )

    # Pattern B' — "NN集" / "NN话" without 第 prefix (织梦字幕组).
    ep_m = CN_EPISODE_LOOSE.search(raw)
    if ep_m:
        episode = int(ep_m.group(1))
        if not _looks_like_year(episode):
            series = (raw[: ep_m.start()] + raw[ep_m.end():]).strip(" -.|")
            season = 1
            season_m = CN_SEASON.search(series)
            if season_m:
                n = _cn_to_int(season_m.group(1))
                if n:
                    season = n
            series = _clean_series(series) or raw
            return ParsedEpisode(
                series_name=series,
                display_name=series,
                season=season,
                episode=episode,
                quality=extract_quality(raw),
            )

    # Pattern F' — "#NN" used directly as the episode marker.
    m = HASHTAG_NUM_EP.search(raw)
    if m:
        episode = int(m.group("episode"))
        if not _looks_like_year(episode):
            series = (raw[: m.start()] + raw[m.end():]).strip(" -._|　")
            series = _clean_series(series) or raw
            return ParsedEpisode(
                series_name=series,
                display_name=series,
                episode=episode,
                quality=extract_quality(raw),
            )

    # Pattern G — "NN_<subtitle>" (zhong ken 中肯字幕組).
    m = UNDERSCORE_EP.search(raw)
    if m:
        episode = int(m.group("episode"))
        if not _looks_like_year(episode):
            series = raw[: m.start("episode")].strip(" -._|　")
            series = _clean_series(series) or raw
            return ParsedEpisode(
                series_name=series,
                display_name=series,
                episode=episode,
                quality=extract_quality(raw),
            )

    # Pattern E' — number glued to source/codec tag (NEO·QSW). This is
    # near-last because the lookahead is fairly loose; we prefer any of
    # the earlier, more specific matches.
    m = QUALITY_GLUE_EP.search(raw)
    if m:
        episode = int(m.group("episode"))
        if not _looks_like_year(episode):
            series = raw[: m.start()].strip(" -._|　")
            series = _clean_series(series) or raw
            return ParsedEpisode(
                series_name=series,
                display_name=series,
                episode=episode,
                quality=extract_quality(raw),
            )

    # Pipe "<title> NN <resolution>" anywhere in a pipe segment (TOC
    # style: "TOC | 吸吸吸吸吸血鬼 04  1080P | AVC AAC | CHT | MP4").
    for idx, p in enumerate(parts):
        m = PIPE_RESOLUTION_EPISODE.search(p)
        if not m:
            continue
        episode = int(m.group("episode"))
        if _looks_like_year(episode):
            continue
        series = parts[1] if len(parts) > 1 else parts[0]
        cleaned_title_seg = p[: m.start("episode")].rstrip(" \u3000-_・")
        if cleaned_title_seg and idx <= 1:
            series = cleaned_title_seg
        group = parts[0] if (idx > 0 and len(parts) > 1) else None
        return ParsedEpisode(
            series_name=_clean_series(series) or raw,
            display_name=_clean_series(series) or raw,
            episode=episode,
            quality=extract_quality(raw),
            group=group,
        )

    # Pattern H — bare dot-separated "E05" (Chainsaw Man scene-release
    # style). Very last because lone "E<NN>" is an easy false positive;
    # only dot-separated filenames tend to use this.
    m = DOT_E_EPISODE.search(raw)
    if m:
        episode = int(m.group("episode"))
        if not _looks_like_year(episode):
            series = raw[: m.start()].strip(" -._|　")
            series = re.sub(r"[\s._\-]+\d{4}$", "", series)
            series = _clean_series(series) or raw
            return ParsedEpisode(
                series_name=series,
                display_name=series,
                episode=episode,
                quality=extract_quality(raw),
            )

    return None


def _build_from_match(raw: str, m: re.Match[str], *, has_group: bool) -> ParsedEpisode:
    group = m.group("group") if has_group else None
    series = _clean_series(m.group("series").strip())
    season_raw = m.group("season")
    season = int(season_raw) if season_raw else 1
    episode = int(m.group("episode"))
    return ParsedEpisode(
        series_name=series,
        display_name=series,
        season=season,
        episode=episode,
        quality=extract_quality(raw),
        group=group,
    )


__all__ = ["ParsedEpisode", "parse_filename", "extract_quality"]
