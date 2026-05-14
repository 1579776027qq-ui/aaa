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
import re
import sys
from dataclasses import dataclass, field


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

# 匹配 Markdown 链接 [title](url) —— 适合 Oscar4KBot 这种带 markdown 格式的 bot
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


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
) -> list[Hit]:
    """
    通过 DM bot 搜索资源。

    流程：
      1. 发送 `/s <keyword>` 给 bot
      2. 等 settle_time 秒接收回复
      3. 解析回复正文里的网盘链接
      4. 解析 inline button：
         - URL 按钮（直接附带网盘链接）→ 收下
         - callback 按钮（点开才出链接）→ 仅当 click_callback_buttons=True 时点击

    参数 click_callback_buttons:
      - False（默认）：保守模式，不主动点 callback，避免反复"点击"被风控
      - True：碰到 callback 按钮（结果列表）就 click，最多点 max_clicks 次
    """
    # 1. 记录起始位置
    last_id = 0
    async for m in client.iter_messages(bot_username, limit=1):
        last_id = m.id
        break

    # 2. 发命令 + 等回复
    await client.send_message(bot_username, f"{command} {keyword}".strip())
    await asyncio.sleep(settle_time)

    new_msgs = []
    async for m in client.iter_messages(bot_username, min_id=last_id, limit=20):
        if m.out:
            continue
        new_msgs.append(m)

    hits: list[Hit] = []
    clicks_used = 0

    # 3. 解析每条 bot 回复
    for m in reversed(new_msgs):                # 旧→新
        text = m.text or ""
        ts = str(m.date) if m.date else ""

        # 3a. 正文里直接出现网盘链接
        # 先尝试 Markdown 形式 [title](url) —— 能拿到 per-entry 的精确标题
        md_pairs = MD_LINK_RE.findall(text)
        md_urls_seen: set[str] = set()
        for title_md, url_md in md_pairs:
            for drive, pat in DRIVE_PATTERNS.items():
                if pat.match(url_md):
                    md_urls_seen.add(url_md)
                    hits.append(Hit(
                        url=url_md,
                        # 只看本条条目的标题 + url，别拿整条消息，会串台
                        password=extract_password(title_md, url_md),
                        drive=drive,
                        title=_truncate(title_md),
                        source=f"bot:{bot_username}",
                        datetime=ts,
                        quality=extract_quality_tags(title_md),
                    ))
        # 兜底：纯文本里直接出现的 url（没包在 markdown 里的）
        for drive, pat in DRIVE_PATTERNS.items():
            for url in pat.findall(text):
                if url in md_urls_seen:
                    continue
                hits.append(Hit(
                    url=url,
                    password=extract_password(text, url),
                    drive=drive,
                    title=_truncate(text),
                    source=f"bot:{bot_username}",
                    datetime=ts,
                    quality=extract_quality_tags(text),
                ))

        # 3b. URL 按钮（最常见的 bot 出链接方式）
        if not m.buttons:
            continue

        for row in m.buttons:
            for btn in row:
                btn_url = getattr(btn, "url", None)
                btn_text = btn.text or ""

                if btn_url:
                    for drive, pat in DRIVE_PATTERNS.items():
                        if pat.match(btn_url):
                            hits.append(Hit(
                                url=btn_url,
                                password=extract_password(text + " " + btn_text + " " + btn_url, btn_url),
                                drive=drive,
                                title=btn_text or _truncate(text),
                                source=f"bot:{bot_username}",
                                datetime=ts,
                                quality=extract_quality_tags(btn_text + " " + text),
                            ))
                    continue

                # 3c. callback 按钮（结果列表，点开才出真链接）
                if click_callback_buttons and clicks_used < max_clicks and hasattr(btn, "data"):
                    try:
                        clicks_used += 1
                        # 点之前先记下当前最后 id
                        pre_click_last = m.id
                        async for tmp in client.iter_messages(bot_username, limit=1):
                            pre_click_last = max(pre_click_last, tmp.id)
                            break

                        await btn.click()
                        await asyncio.sleep(click_wait)

                        # 取点击后产生的新消息 + 当前消息的可能 edit
                        # 简单做：扫一下新增的 / 被编辑的消息正文
                        async for after_msg in client.iter_messages(bot_username, limit=3):
                            if after_msg.out:
                                continue
                            atext = after_msg.text or ""
                            for drive, pat in DRIVE_PATTERNS.items():
                                for url in pat.findall(atext):
                                    hits.append(Hit(
                                        url=url,
                                        password=extract_password(atext, url),
                                        drive=drive,
                                        title=btn_text or _truncate(atext),
                                        source=f"bot:{bot_username}",
                                        datetime=str(after_msg.date) if after_msg.date else ts,
                                        quality=extract_quality_tags(atext),
                                    ))
                            # 解析 after_msg.buttons 里的 URL 按钮
                            if after_msg.buttons:
                                for r2 in after_msg.buttons:
                                    for b2 in r2:
                                        b2_url = getattr(b2, "url", None)
                                        if not b2_url:
                                            continue
                                        for drive, pat in DRIVE_PATTERNS.items():
                                            if pat.match(b2_url):
                                                hits.append(Hit(
                                                    url=b2_url,
                                                    password=extract_password(
                                                        atext + " " + (b2.text or "") + " " + b2_url,
                                                        b2_url,
                                                    ),
                                                    drive=drive,
                                                    title=b2.text or _truncate(atext),
                                                    source=f"bot:{bot_username}",
                                                    datetime=str(after_msg.date) if after_msg.date else ts,
                                                    quality=extract_quality_tags((b2.text or "") + " " + atext),
                                                ))
                    except Exception as e:
                        sys.stderr.write(f"[bot:{bot_username}] click failed: {e}\n")

    # 去重：按 url
    seen: set[str] = set()
    deduped: list[Hit] = []
    for h in hits:
        if not h.url or h.url in seen:
            continue
        seen.add(h.url)
        deduped.append(h)
    return deduped


def _truncate(s: str, n: int = 200) -> str:
    s = (s or "").replace("\n", " ").strip()
    return s if len(s) <= n else (s[:n] + "...")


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
