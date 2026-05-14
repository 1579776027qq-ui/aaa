"""
通过 DM TG bot 用 /s <kw> 搜索，解析回复里的网盘链接。

适用 Oscar4KBot 这类频道配套搜索 bot。前提：你已经用 telethon 完成手机号登录、
session 文件可用。

两个对外函数：
    probe_bot(client, bot, keyword)   ← 第一次用：看 bot 回复的真实结构
    search_via_bot(client, bot, keyword) ← 跑通后：批量抽链接
"""

from __future__ import annotations

import asyncio
import logging
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)


QUALITY_HINTS = [
    "REMUX", "蓝光原盘", "原盘", "4K REMUX", "UHD", "BD-MAX",
    "杜比视界", "DV", "HDR10", "HDR", "Atmos", "杜比全景声",
    "2160P", "4K", "1080P", "WEB-DL", "WEBRip", "BluRay",
    "臻彩", "HEVC", "H265", "H.265",
]

DRIVE_PATTERNS = {
    "quark":  re.compile(r"https?://pan\.quark\.cn/s/[A-Za-z0-9]+"),
    "aliyun": re.compile(r"https?://(?:www\.)?(?:aliyundrive|alipan)\.com/s/[A-Za-z0-9]+"),
    "baidu":  re.compile(r"https?://pan\.baidu\.com/s/[\w\-?=&]+"),
    "uc":     re.compile(r"https?://drive\.uc\.cn/s/[\w\-?=&]+"),
    "115":    re.compile(r"https?://115\.com/s/[\w\-?=&]+"),
    "xunlei": re.compile(r"https?://pan\.xunlei\.com/s/[\w\-?=&]+"),
    "123":    re.compile(r"https?://www\.123pan\.com/s/[\w\-?=&]+"),
}

PWD_PATTERNS = [
    re.compile(r"提取[码碼]\s*[:：]?\s*([A-Za-z0-9]{4,8})"),
    re.compile(r"[?&]pwd=([A-Za-z0-9]{4,8})"),
    re.compile(r"密码\s*[:：]?\s*([A-Za-z0-9]{4,8})"),
    re.compile(r"\b([A-Za-z0-9]{4})\b\s*(?:提取|密码)"),
]

# 匹配 Markdown 链接 [title](url) —— 适合 Oscar4KBot 这种带 markdown 格式的 bot。
# 同时收 tg://… 内部 deep-link(点 "夸克/百度网盘" 入口走的就是 tg://resolve)。
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(((?:https?|tg)://[^)\s]+)\)")

# tg://resolve?domain=<bot>&start=<token> —— 等价于在 TG 客户端点开后给 bot 发
# `/start <token>`,bot 才会回真正含网盘链接的详情消息。Oscar4KBot 这类聚合搜索
# bot 用这种 deep-link 把多个 drive 入口铺在结果列表里。
TG_DEEPLINK_RE = re.compile(
    r"tg://resolve\?domain=([\w_]+)&start=([\w_-]+)",
    re.IGNORECASE,
)


@dataclass
class Hit:
    url: str
    password: str = ""
    drive: str = ""
    title: str = ""
    source: str = ""
    datetime: str = ""
    quality: list[str] = field(default_factory=list)


def extract_quality_tags(text: str) -> list[str]:
    if not text:
        return []
    upper = text.upper()
    tags = [q for q in QUALITY_HINTS if q.upper() in upper]
    return list(dict.fromkeys(tags))


def extract_password(text: str, url: str = "") -> str:
    haystack = (text or "") + " " + (url or "")
    for pat in PWD_PATTERNS:
        m = pat.search(haystack)
        if m:
            return m.group(1)
    return ""


# ----------------------------------------------------------------------------
# 1) PROBE：先用这个看 bot 回复长什么样
# ----------------------------------------------------------------------------

async def probe_bot(
    client,
    bot_username: str,
    keyword: str,
    *,
    command: str = "/s",
    settle_time: float = 5.0,
) -> None:
    """
    发 /s <keyword> 给 bot，把回复结构（文本 + 按钮）打印出来。
    用法：
        async with TelegramClient(...) as client:
            await probe_bot(client, "Oscar4KBot", "沙丘")
    """
    # 锚定时间点：发命令前先记下最后一条 msg id
    last_id = 0
    async for m in client.iter_messages(bot_username, limit=1):
        last_id = m.id
        break

    await client.send_message(bot_username, f"{command} {keyword}".strip())
    await asyncio.sleep(settle_time)

    msgs = []
    async for m in client.iter_messages(bot_username, min_id=last_id, limit=20):
        if m.out:
            continue
        msgs.append(m)

    print(f"\n=== {bot_username} 对 `{command} {keyword}` 的回复 ({len(msgs)} 条) ===\n")
    for m in reversed(msgs):
        print(f"--- msg id={m.id}  date={m.date}  edited={m.edit_date} ---")
        if m.text:
            print(f"TEXT ({len(m.text)} chars):")
            print(m.text[:1200])
            print("...(truncated)" if len(m.text) > 1200 else "")
        else:
            print("TEXT: (空)")

        if m.buttons:
            print(f"BUTTONS ({sum(len(r) for r in m.buttons)} total):")
            for i, row in enumerate(m.buttons):
                for j, btn in enumerate(row):
                    btn_url = getattr(btn, "url", None)
                    btn_data = getattr(btn, "data", None)
                    print(f"  [{i},{j}] text={btn.text!r}", end="")
                    if btn_url:
                        print(f"  url={btn_url}")
                    elif btn_data:
                        print(f"  callback_data={btn_data!r}")
                    else:
                        print("  (other type)")
        else:
            print("BUTTONS: (无)")
        print()


# ----------------------------------------------------------------------------
# 2) SEARCH：跑通 probe 看清楚结构后用这个
# ----------------------------------------------------------------------------

# ----------------------------------------------------------------------------
# Internal helpers (adaptive wait + click intent collection)
# ----------------------------------------------------------------------------

async def _wait_for_silence(
    client,
    chat,
    since_id: int,
    *,
    max_wait: float,
    silence: float = 1.0,
    poll_interval: float = 0.3,
) -> tuple[int, list]:
    """Poll ``chat`` for new bot messages until ``silence`` seconds pass
    without a new arrival, or ``max_wait`` total elapsed.

    Returns ``(new_since_id, new_msgs)``. ``new_msgs`` are in fetch order
    (newest-first per Telethon's iter_messages), but only msgs with
    ``id > since_id``.
    """
    start = time.monotonic()
    cur_since_id = since_id
    msgs_by_id: dict[int, Any] = {}
    last_change = None  # set on first new msg seen

    while True:
        now = time.monotonic()
        elapsed = now - start
        if elapsed >= max_wait:
            break
        if last_change is not None and (now - last_change) >= silence:
            break

        # Sleep before next poll, but don't oversleep our budget
        remaining = max_wait - elapsed
        await asyncio.sleep(min(poll_interval, max(remaining, 0.0)))

        # iter_messages with min_id is exclusive: returns msgs with id > min_id
        async for m in client.iter_messages(chat, min_id=cur_since_id, limit=20):
            if m.out:
                continue
            if m.id in msgs_by_id:
                continue
            msgs_by_id[m.id] = m
            if m.id > cur_since_id:
                cur_since_id = m.id
            last_change = time.monotonic()

    # iter_messages returns newest-first; preserve that ordering for callers.
    new_msgs = sorted(msgs_by_id.values(), key=lambda x: x.id, reverse=True)
    return cur_since_id, new_msgs


@dataclass
class _ClickIntent:
    """A pending click to fire later in parallel."""
    kind: str  # "deep" (send /start) or "btn" (callback button)
    title_hint: str = ""  # best-effort title from search-result context
    # For "deep":
    deep_bot: str = ""
    deep_token: str = ""
    # For "btn":
    button: Any = None
    btn_text: str = ""
    # Where to read response from (chat ref the bot replies in)
    response_chat: str = ""
    # Timestamp fallback for hits parsed from responses
    parent_ts: str = ""


def _parse_msg_for_hits(
    m: Any,
    *,
    bot_username: str,
    title_override: str = "",
) -> list[Hit]:
    """Extract drive-URL Hits directly from a single message's text + URL buttons.

    Does NOT click anything. ``title_override`` if non-empty wins over
    body-derived title.
    """
    out: list[Hit] = []
    text = m.text or ""
    ts = str(m.date) if m.date else ""

    # Markdown links [title](url)
    md_pairs = MD_LINK_RE.findall(text)
    md_urls_seen: set[str] = set()
    for title_md, url_md in md_pairs:
        for drive, pat in DRIVE_PATTERNS.items():
            if pat.match(url_md):
                md_urls_seen.add(url_md)
                out.append(Hit(
                    url=url_md,
                    password=extract_password(title_md, url_md),
                    drive=drive,
                    title=_truncate(title_override or title_md),
                    source=f"bot:{bot_username}",
                    datetime=ts,
                    quality=extract_quality_tags(title_md),
                ))

    # Bare URLs in text
    for drive, pat in DRIVE_PATTERNS.items():
        for url in pat.findall(text):
            if url in md_urls_seen:
                continue
            out.append(Hit(
                url=url,
                password=extract_password(text, url),
                drive=drive,
                title=_truncate(title_override or text),
                source=f"bot:{bot_username}",
                datetime=ts,
                quality=extract_quality_tags(text),
            ))

    # URL buttons (inline keyboard with `url=`)
    if m.buttons:
        for row in m.buttons:
            for btn in row:
                btn_url = getattr(btn, "url", None)
                if not btn_url:
                    continue
                btn_text = btn.text or ""
                for drive, pat in DRIVE_PATTERNS.items():
                    if pat.match(btn_url):
                        out.append(Hit(
                            url=btn_url,
                            password=extract_password(
                                text + " " + btn_text + " " + btn_url, btn_url,
                            ),
                            drive=drive,
                            title=_truncate(title_override or btn_text or text),
                            source=f"bot:{bot_username}",
                            datetime=ts,
                            quality=extract_quality_tags(btn_text + " " + text),
                        ))
    return out


def _collect_click_intents(
    msgs: list,
    *,
    bot_username: str,
) -> list[_ClickIntent]:
    """From initial bot messages, harvest tg:// deep-link tokens AND inline
    callback buttons that need clicking to reveal real URLs.
    """
    intents: list[_ClickIntent] = []
    seen_deep_tokens: set[tuple[str, str]] = set()

    for m in reversed(msgs):  # oldest first so order is stable
        text = m.text or ""
        ts = str(m.date) if m.date else ""

        # tg://resolve?domain=BOT&start=TOKEN inside markdown links
        for title_md, url_md in MD_LINK_RE.findall(text):
            if not url_md.lower().startswith("tg://"):
                continue
            dm = TG_DEEPLINK_RE.match(url_md)
            if not dm:
                continue
            deep_bot = dm.group(1)
            deep_token = dm.group(2)
            if (deep_bot, deep_token) in seen_deep_tokens:
                continue
            seen_deep_tokens.add((deep_bot, deep_token))

            rid_m = re.search(r"\d+", deep_token)
            title_hint = (
                _find_result_title(text, rid_m.group(0)) if rid_m else ""
            )
            intents.append(_ClickIntent(
                kind="deep",
                deep_bot=deep_bot,
                deep_token=deep_token,
                title_hint=title_hint,
                response_chat=deep_bot,
                parent_ts=ts,
            ))

        # Inline callback buttons (`btn.data` present, no `btn.url`)
        if m.buttons:
            for row in m.buttons:
                for btn in row:
                    btn_url = getattr(btn, "url", None)
                    btn_data = getattr(btn, "data", None)
                    if btn_url or btn_data is None:
                        continue
                    intents.append(_ClickIntent(
                        kind="btn",
                        button=btn,
                        btn_text=btn.text or "",
                        title_hint=btn.text or "",
                        response_chat=bot_username,
                        parent_ts=ts,
                    ))
    return intents


# ----------------------------------------------------------------------------
# Public API: search_via_bot + SearchSession (streaming with bg drain)
# ----------------------------------------------------------------------------


@dataclass
class SearchSession:
    """Live search session with incremental hit collection.

    ``hits`` is a shared list mutated by the background runner. Callers should
    treat it as read-only and snapshot it with ``list(session.hits)`` to get a
    stable view.

    Events:
      * ``first_batch_ready`` fires once ``len(hits) >= first_batch_size`` or
        the runner has fully finished (whichever first). Lets the API return
        an initial page quickly while the bg drain continues.
      * ``drain_done`` fires when the runner has finished (all click intents
        processed or naturally early-stopped).
    """
    keyword: str
    first_batch_size: int = 6
    hits: list[Hit] = field(default_factory=list)
    seen_urls: set[str] = field(default_factory=set)
    first_batch_ready: asyncio.Event = field(default_factory=asyncio.Event)
    drain_done: asyncio.Event = field(default_factory=asyncio.Event)
    bg_task: object = field(default=None, repr=False)
    error: BaseException | None = field(default=None, repr=False)
    started_at: float = field(default_factory=time.monotonic)

    def add_hit(self, h: Hit) -> bool:
        """Append ``h`` if its URL is new. Returns True iff added."""
        if not h.url or h.url in self.seen_urls:
            return False
        self.seen_urls.add(h.url)
        self.hits.append(h)
        if len(self.hits) >= self.first_batch_size:
            self.first_batch_ready.set()
        return True

    def add_hits(self, hits: list[Hit]) -> int:
        return sum(1 for h in hits if self.add_hit(h))

    @property
    def is_done(self) -> bool:
        return self.drain_done.is_set()


async def _run_search_into_session(
    session: SearchSession,
    client,
    bot_username: str,
    keyword: str,
    *,
    command: str,
    settle_time: float,
    click_callback_buttons: bool,
    click_wait: float,
    max_clicks: int,
    parallel_clicks: int,
    silence_settle: float,
    silence_click: float,
    max_total_hits: int,
) -> None:
    """Internal runner: drives the full search, appending into ``session``.

    Always sets ``first_batch_ready`` and ``drain_done`` before returning,
    even on exception (so awaiters can unblock).
    """
    try:
        t_search_start = time.monotonic()

        # 1. anchor
        last_id = 0
        async for m in client.iter_messages(bot_username, limit=1):
            last_id = m.id
            break

        # 2. send + adaptive wait
        t_send = time.monotonic()
        await client.send_message(bot_username, f"{command} {keyword}".strip())
        last_id, initial_msgs = await _wait_for_silence(
            client, bot_username, last_id,
            max_wait=settle_time,
            silence=silence_settle,
        )
        log.info(
            "[timing] /s done: %d initial msgs in %.3fs (cap=%.1fs)",
            len(initial_msgs), time.monotonic() - t_send, settle_time,
        )

        # 3. parse initial messages
        for m in initial_msgs:
            session.add_hits(_parse_msg_for_hits(m, bot_username=bot_username))

        # 4. collect click intents
        click_intents: list[_ClickIntent] = []
        if click_callback_buttons:
            click_intents = _collect_click_intents(initial_msgs, bot_username=bot_username)
            if len(click_intents) > max_clicks:
                log.info(
                    "[timing] capping clicks: %d intents -> %d (max_clicks)",
                    len(click_intents), max_clicks,
                )
                click_intents = click_intents[:max_clicks]

        clicks_used = 0
        if click_intents:
            by_chat: dict[str, list[_ClickIntent]] = {}
            for ci in click_intents:
                by_chat.setdefault(ci.response_chat, []).append(ci)

            sem = asyncio.Semaphore(max(1, int(parallel_clicks)))

            async def _fire(ci: _ClickIntent) -> None:
                async with sem:
                    try:
                        if ci.kind == "deep":
                            await client.send_message(ci.deep_bot, f"/start {ci.deep_token}")
                        else:
                            await ci.button.click()
                    except Exception as exc:
                        log.warning(
                            "click failed (kind=%s deep=%s/%s btn=%s): %s",
                            ci.kind, ci.deep_bot, ci.deep_token, ci.btn_text, exc,
                        )

            stop_all = False
            for chat, chat_clicks in by_chat.items():
                if stop_all:
                    break
                chat_anchor = 0
                async for m in client.iter_messages(chat, limit=1):
                    chat_anchor = m.id
                    break

                wave_size = max(1, int(parallel_clicks) * 2)
                i = 0
                while i < len(chat_clicks):
                    wave = chat_clicks[i : i + wave_size]
                    t_wave = time.monotonic()

                    pre_wave_id = chat_anchor
                    async for m in client.iter_messages(chat, limit=1):
                        pre_wave_id = max(pre_wave_id, m.id)
                        break

                    await asyncio.gather(*[_fire(c) for c in wave])
                    clicks_used += len(wave)

                    wave_max_wait = min(
                        click_wait * max(2.0, len(wave) * 0.6),
                        max(click_wait, 6.0),
                    )
                    chat_anchor, post_msgs = await _wait_for_silence(
                        client, chat, pre_wave_id,
                        max_wait=wave_max_wait,
                        silence=silence_click,
                    )
                    log.info(
                        "[timing] click wave %d (size=%d): %.3fs, %d resp msgs (cap=%.1fs)",
                        i // wave_size, len(wave),
                        time.monotonic() - t_wave, len(post_msgs), wave_max_wait,
                    )

                    for m in post_msgs:
                        session.add_hits(_parse_msg_for_hits(m, bot_username=bot_username))

                    i += len(wave)

                    # Hard cap (mostly safety; max_total_hits is much higher than first_batch_size)
                    if max_total_hits > 0 and len(session.hits) >= max_total_hits:
                        log.info(
                            "[timing] hard stop: %d hits >= %d (max_total_hits)",
                            len(session.hits), max_total_hits,
                        )
                        stop_all = True
                        break

                    # No-progress break: 0 responses AND we already have some hits
                    if not post_msgs and session.hits:
                        log.info(
                            "[timing] early stop: wave returned 0 msgs, %d hits already",
                            len(session.hits),
                        )
                        stop_all = True
                        break

        log.info(
            "[timing] session done: %d hits, %d clicks, total %.3fs (first_batch=%s)",
            len(session.hits), clicks_used,
            time.monotonic() - t_search_start,
            "ready" if session.first_batch_ready.is_set() else "not-set",
        )
    except BaseException as exc:
        session.error = exc
        log.exception("search session failed for kw=%s", keyword)
    finally:
        # Unblock any waiters even if we crashed or finished without ever
        # reaching first_batch_size.
        session.first_batch_ready.set()
        session.drain_done.set()


async def start_search_session(
    client,
    bot_username: str,
    keyword: str,
    *,
    command: str = "/s",
    settle_time: float = 5.0,
    click_callback_buttons: bool = True,
    click_wait: float = 2.5,
    max_clicks: int = 20,
    parallel_clicks: int = 3,
    silence_settle: float = 1.0,
    silence_click: float = 1.0,
    first_batch_size: int = 6,
    max_total_hits: int = 50,
) -> SearchSession:
    """Start a streaming search session.

    Returns once ``first_batch_size`` unique URLs are collected OR the runner
    finishes (whichever first). The bg task keeps running until naturally
    done; readers can poll ``session.hits`` for newly drained results.

    Always pair with a session cache that eventually drops/cleans the
    session (the bg task otherwise leaks until the loop exits).
    """
    session = SearchSession(keyword=keyword, first_batch_size=first_batch_size)
    session.bg_task = asyncio.create_task(
        _run_search_into_session(
            session, client, bot_username, keyword,
            command=command,
            settle_time=settle_time,
            click_callback_buttons=click_callback_buttons,
            click_wait=click_wait,
            max_clicks=max_clicks,
            parallel_clicks=parallel_clicks,
            silence_settle=silence_settle,
            silence_click=silence_click,
            max_total_hits=max_total_hits,
        )
    )
    # Wait for first batch or drain done, whichever first.
    await session.first_batch_ready.wait()
    return session


async def search_via_bot(
    client,
    bot_username: str,
    keyword: str,
    *,
    command: str = "/s",
    settle_time: float = 5.0,
    click_callback_buttons: bool = False,
    click_wait: float = 2.5,
    max_clicks: int = 20,
    parallel_clicks: int = 3,
    silence_settle: float = 1.0,
    silence_click: float = 1.0,
    max_unique_hits: int = 6,
) -> list[Hit]:
    """Synchronous façade: run a full search, return the deduped hits list.

    This is the backwards-compatible API. Existing callers that don't need
    streaming/pagination should keep using it. Internally it drives a
    :class:`SearchSession` and awaits ``drain_done`` before returning.
    """
    session = SearchSession(keyword=keyword, first_batch_size=max_unique_hits)
    await _run_search_into_session(
        session, client, bot_username, keyword,
        command=command,
        settle_time=settle_time,
        click_callback_buttons=click_callback_buttons,
        click_wait=click_wait,
        max_clicks=max_clicks,
        parallel_clicks=parallel_clicks,
        silence_settle=silence_settle,
        silence_click=silence_click,
        max_total_hits=max_unique_hits,
    )
    return list(session.hits)


def _truncate(s: str, n: int = 200) -> str:
    s = (s or "").replace("\n", " ").strip()
    return s if len(s) <= n else (s[:n] + "...")


def _find_result_title(text: str, result_id: str) -> str:
    """从搜索结果列表里把 #<result_id> 那条的标题抠出来。

    e.g. 文本里有 `1) #33495 [鬼灭之刃 …](https://t.me/…)`,传入 `33495` 拿到
    `鬼灭之刃 …` 作为 hit 的 title。找不到就回空串。
    """
    if not result_id:
        return ""
    pat = re.compile(rf"#{re.escape(result_id)}\s*\[([^\]]+)\]")
    m = pat.search(text or "")
    return m.group(1) if m else ""


# ----------------------------------------------------------------------------
# CLI 自检：先 probe，再 search
#   python bot_search.py probe Oscar4KBot 沙丘
#   python bot_search.py search Oscar4KBot 沙丘 --click
# ----------------------------------------------------------------------------
if __name__ == "__main__":
    import argparse
    import os

    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["probe", "search"])
    ap.add_argument("bot", help="bot username, 不带 @")
    ap.add_argument("keyword")
    ap.add_argument("--command", default="/s")
    ap.add_argument("--session", default=os.path.expanduser("~/.config/pansearch/tg.session"))
    ap.add_argument("--api-id", type=int, default=17349)
    ap.add_argument("--api-hash", default="344583e45741c457fe1862106095a5eb")
    ap.add_argument("--click", action="store_true", help="search 模式下点击 callback 按钮")
    ap.add_argument("--settle", type=float, default=5.0)
    args = ap.parse_args()

    from telethon import TelegramClient
    os.makedirs(os.path.dirname(args.session), exist_ok=True)

    async def _run():
        client = TelegramClient(args.session, args.api_id, args.api_hash)
        await client.start()
        try:
            if args.mode == "probe":
                await probe_bot(client, args.bot, args.keyword,
                                command=args.command, settle_time=args.settle)
            else:
                hits = await search_via_bot(
                    client, args.bot, args.keyword,
                    command=args.command, settle_time=args.settle,
                    click_callback_buttons=args.click,
                )
                print(f"\n=== {len(hits)} hits ===")
                for i, h in enumerate(hits, 1):
                    print(f"[{i}] [{h.drive}] {h.title[:80]}")
                    print(f"    🔗 {h.url}")
                    if h.password:
                        print(f"    🔑 {h.password}")
                    if h.quality:
                        print(f"    🎬 {' | '.join(h.quality[:6])}")
                    print()
        finally:
            await client.disconnect()

    asyncio.run(_run())
