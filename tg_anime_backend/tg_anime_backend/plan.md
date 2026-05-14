# TG Anime 流式入库 Emby — 实施方案 (Spec for AI Implementer)
 
> 目标读者：另一个 AI / 工程师，直接按本文档实现，不再做架构决策。
> 实现语言：Python 3.10+，跑在 **Windows 笔记本** 上。
 
---
 
## 0. 一句话目标
 
用户已有：登录好的 Telethon session、笔记本上跑着 Emby、想在手机用 VidHub/Emby App 看动漫。
建一套：**索引器 + HTTP 流代理 + .strm 文件**，让 Emby 把 TG 字幕组频道里的视频当成本地媒体库，所有播放都是流式（**视频字节不落硬盘**）。
 
```
[字幕组 TG 频道]
      ↓ Telethon 扫
[本地 SQLite 索引] ── 写 ── [.strm 文件] ── Emby 扫库 ──> Emby 媒体库
                                                              ↑
                                                              │ 手机/iPad 客户端
                                                              │  (VidHub/Emby App)
                                                              │
                                                       播放请求 URL
                                                              ↓
                                              [FastAPI 流代理 :8080]
                                                              ↓ Telethon iter_download
                                                         [TG 服务器]
```
 
---
 
## 1. 约束 & 前提
 
### 必须遵守
- **硬盘容量小**：不持久化视频文件，看完即丢
- **复用既有 Telethon session**：路径 `C:\Users\15797\.config\pansearch\tg.session`（如不存在，回退到代码目录下的 `tg.session`）
- **不动既有 `search.py` / `bot_search.py`**：这是个独立新模块，不要 import 它们
- **Windows 路径**：全程用 `pathlib.Path`，不要 hardcode `/`
- **不要重新登录**：session 已认证；如果代码触发了 phone 输入 prompt 说明配置错了
 
### 已知环境
- Python 3.10+，已装 `telethon`
- Emby Server 已装在笔记本，默认端口 `8096`
- Telegram api_id=`17349`, api_hash=`344583e45741c457fe1862106095a5eb`（Telegram Desktop 公开凭据，已验证可用）
 
---
 
## 2. 项目结构
 
```
tg_anime/
├─ __init__.py
├─ config.py            # 加载 config.yaml
├─ config.yaml          # 用户配置（频道列表、路径、端口）
├─ tg_client.py         # TelegramClient 单例 wrapper
├─ db.py                # SQLite schema + CRUD
├─ parser.py            # 文件名/caption → (series, season, episode, quality)
├─ indexer.py           # 扫频道、写 DB、写 .strm
├─ strm.py              # .strm 文件生成（Emby 命名规范）
├─ proxy.py             # FastAPI 流代理（含 HTTP Range）
├─ scheduler.py         # APScheduler 跑 indexer.run() 周期任务
├─ tmdb.py              # （可选）TMDB 海报刮削
├─ emby.py              # （可选）调 Emby API 触发库扫描
├─ main.py              # python -m tg_anime → 启动 proxy + scheduler
├─ tests/
│   ├─ test_parser.py
│   └─ fixtures/captions.txt
├─ data/
│   └─ anime.db         # SQLite，启动时自动建
└─ logs/
    └─ tg_anime.log
```
 
---
 
## 3. 依赖
 
```
pip install telethon fastapi uvicorn[standard] pyyaml apscheduler httpx
```
 
`requirements.txt`：
```
telethon>=1.34
fastapi>=0.110
uvicorn[standard]>=0.27
pyyaml>=6
apscheduler>=3.10
httpx>=0.27
```
 
---
 
## 4. 配置文件 `config.yaml`
 
```yaml
telethon:
  # 优先级：环境变量 TG_SESSION > 此路径 > ./tg.session
  session_path: "C:/Users/15797/.config/pansearch/tg.session"
  api_id: 17349
  api_hash: "344583e45741c457fe1862106095a5eb"
  # 伪装成 Telegram Desktop（关键，session 是用 Desktop 凭据建的）
  device_model: "Desktop"
  system_version: "Windows 10"
  app_version: "4.16.8 x64"
  lang_code: "zh"
  system_lang_code: "zh-CN"
 
channels:
  # 字幕组 TG 频道用户名（不带 @）。先放 1-2 个跑通，再加
  - LoliHouse
  # - MingYSubs
  # - fyycomic
 
paths:
  # SQLite 等元数据存哪
  data_dir: "C:/Users/15797/AppData/Local/tg_anime"
  # Emby 扫描的媒体根目录。.strm 会写到这里
  media_root: "D:/Anime"
  # 日志目录
  log_dir: "C:/Users/15797/AppData/Local/tg_anime/logs"
 
proxy:
  host: "127.0.0.1"
  port: 8080
  # 单个 chunk 大小（影响首帧延迟和吞吐）
  chunk_size: 65536  # 64KB
  # TG iter_download 内部请求块（必须是 4KB 的整数倍，且 ≤ 1MB）
  request_size: 524288  # 512KB
 
indexer:
  # 周期任务间隔（分钟）
  interval_minutes: 15
  # 每个频道单次最多扫多少条消息（增量扫，新消息为主）
  max_messages_per_run: 200
  # 哪些 mime 算视频
  video_mime_prefixes:
    - "video/"
  # 跳过文件名匹配这些的（预告、CM、NCOP/NCED 等）
  skip_patterns:
    - "(?i)\\bPV\\d?\\b"
    - "(?i)\\bCM\\d?\\b"
    - "(?i)NCOP|NCED|menu|preview"
 
emby:
  # 可选：自动通知 Emby 扫库。留空则依赖 Emby 自动扫描
  enabled: false
  url: "http://127.0.0.1:8096"
  api_key: ""
 
tmdb:
  # 可选：刮削海报。留空则用 Emby 自带刮削
  enabled: false
  api_key: ""
  language: "zh-CN"
 
logging:
  level: "INFO"
```
 
---
 
## 5. SQLite Schema
 
文件：`{paths.data_dir}/anime.db`。启动时若不存在则 `CREATE TABLE IF NOT EXISTS`。
 
```sql
CREATE TABLE IF NOT EXISTS series (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  name          TEXT NOT NULL UNIQUE,        -- 规范化后的作品名，作为目录名
  display_name  TEXT,                         -- 友好展示名（可与 name 不同）
  alt_names     TEXT,                         -- JSON 数组：别名/原名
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
  file_size    INTEGER,                       -- 字节
  mime_type    TEXT,
  duration     INTEGER,                       -- 秒，可空
  quality      TEXT,                          -- JSON: ["1080p","HEVC","WebRip"]
  caption      TEXT,                          -- 原始消息文本/caption（截前 1KB）
  posted_at    DATETIME,                      -- TG 消息发布时间（UTC）
  indexed_at   DATETIME DEFAULT CURRENT_TIMESTAMP,
  strm_path    TEXT,                          -- 写出的 .strm 绝对路径
  UNIQUE(channel, msg_id)
);
 
CREATE INDEX IF NOT EXISTS idx_ep_series  ON episodes(series_id);
CREATE INDEX IF NOT EXISTS idx_ep_posted  ON episodes(posted_at);
CREATE INDEX IF NOT EXISTS idx_ep_sseason ON episodes(series_id, season, episode);
```
 
---
 
## 6. 文件名解析 (`parser.py`)
 
### 输入
TG 消息的 `file_name`（首选）或 `caption` 文本。
 
### 输出
```python
@dataclass
class ParsedEpisode:
    series_name: str          # 规范化作品名（用于 series.name）
    display_name: str         # 展示名（带年份/季信息可选）
    season: int = 1
    episode: int              # 集数
    quality: list[str]        # ["1080p","HEVC","WebRip","AAC"]
    group: str | None = None  # 字幕组
```
 
### 主要 pattern（按优先级试）
 
**Pattern A — LoliHouse / 喵萌奶茶屋 / 沸羊羊 等通用方括号格式**
```
[字幕组名] 作品名 - 01 [WebRip 1080p HEVC-10bit AAC][CHS].mp4
[字幕组名] 作品名 - S02E01 [1080p].mkv
[LoliHouse] Yomi no Tsugai - 07 [WebRip 1080p HEVC-10bit AAC ASSx2].mkv
```
正则：
```python
GROUP_BRACKET = re.compile(
    r"^\[(?P<group>[^\]]+)\]\s*"
    r"(?P<series>.+?)\s*-\s*"
    r"(?:S(?P<season>\d{1,2})E)?(?P<episode>\d{1,3})(?:v\d)?\s*"
    r"(?:\[.+\])?",
    re.IGNORECASE,
)
```
 
**Pattern B — 中文"第 N 话/集"**
```
[喵萌奶茶屋&LoliHouse] 转生史莱姆 第四季 - 01 [WebRip 1080p HEVC AAC].mkv
转生史莱姆 第四季 第01集 1080p.mkv
```
- 解析"第 N 季" → season = N
- 解析"第 N 集/话" → episode = N
 
**Pattern C — 兜底 S01E01**
```
Title.S01E01.1080p.WEB-DL.mkv
```
正则：`r"S(\d{1,2})E(\d{1,3})"`
 
### 质量标签提取
扫文件名 + caption，命中即加入 `quality` 列表：
```python
QUALITY_KEYWORDS = [
    "2160p", "1080p", "720p", "480p",
    "4K", "UHD", "HDR", "HDR10", "DV", "Dolby Vision",
    "REMUX", "BDRip", "WebRip", "WEB-DL", "BluRay", "BD",
    "HEVC", "H.265", "H265", "x265", "H.264", "x264", "AV1",
    "AAC", "FLAC", "Opus", "Atmos", "DDP",
    "CHS", "CHT", "JPSC", "GB", "BIG5",
]
```
 
### 作品名规范化
- 去除首尾空格、全角空格转半角
- 去除常见后缀 `(TV)`、`劇場版` 在 display_name 保留但 series_name 也保留
- "Re：从零开始的异世界生活 第四季" → series_name = "Re：从零开始的异世界生活 第四季"
  （**带季信息**作为 series 名，便于 Emby 刮削）
 
### 必须有单元测试
`tests/test_parser.py` 包含至少 10 个 fixture，覆盖上述所有 pattern。AI 实现者必须**先写测试，再写代码，跑通**。
 
---
 
## 7. Telethon Client (`tg_client.py`)
 
```python
from telethon import TelegramClient
from telethon.sessions import SQLiteSession
 
_client: TelegramClient | None = None
 
async def get_client(cfg) -> TelegramClient:
    """单例。第一次调用时建立连接，复用 session 文件。
    不存在 session 文件 → raise RuntimeError（绝不交互式登录）。"""
    global _client
    if _client is not None and _client.is_connected():
        return _client
    
    session = Path(cfg.telethon.session_path)
    if not session.exists():
        raise RuntimeError(f"Session file missing: {session}. Login via search.py first.")
    
    _client = TelegramClient(
        str(session),
        cfg.telethon.api_id,
        cfg.telethon.api_hash,
        device_model=cfg.telethon.device_model,
        system_version=cfg.telethon.system_version,
        app_version=cfg.telethon.app_version,
        lang_code=cfg.telethon.lang_code,
        system_lang_code=cfg.telethon.system_lang_code,
    )
    await _client.connect()
    if not await _client.is_user_authorized():
        raise RuntimeError("Session exists but not authorized. Re-login.")
    return _client
 
async def get_message(channel: str, msg_id: int):
    client = await get_client(...)
    msg = await client.get_messages(channel, ids=msg_id)
    return msg
```
 
⚠️ **必须**：FastAPI 是 async，所有 Telethon 调用走同一个 event loop，**不要**在 thread pool 里调。
 
---
 
## 8. Indexer (`indexer.py`)
 
### 入口
```python
async def index_channel(channel: str, limit: int) -> int:
    """扫一个频道。返回新增 episode 数。"""
 
async def run() -> dict[str, int]:
    """扫所有 config.channels。返回 {channel: new_count}。"""
```
 
### 逻辑
 
```python
async def index_channel(channel, limit):
    client = await get_client(cfg)
    new_count = 0
    
    # 增量：从 DB 查该频道已知最大 msg_id，只扫更新的
    last_msg_id = db.get_max_msg_id(channel)
    
    async for msg in client.iter_messages(channel, limit=limit, min_id=last_msg_id):
        # 1. 必须是视频
        if not _is_video(msg):
            continue
        
        # 2. 跳过预告 / OP / ED
        text = (msg.file.name if msg.file else "") + " " + (msg.text or "")
        if any(re.search(p, text) for p in cfg.indexer.skip_patterns):
            continue
        
        # 3. 解析文件名
        parsed = parse_filename(msg.file.name if msg.file else msg.text or "")
        if parsed is None:
            log.info("Skip unparseable: %s msg=%s", channel, msg.id)
            continue
        
        # 4. 写 DB
        series_id = db.get_or_create_series(parsed.series_name, parsed.display_name)
        episode_id = db.insert_episode(
            channel=channel, msg_id=msg.id, series_id=series_id,
            season=parsed.season, episode=parsed.episode,
            file_name=msg.file.name, file_size=msg.file.size,
            mime_type=msg.file.mime_type, duration=getattr(msg.file, "duration", None),
            quality=json.dumps(parsed.quality),
            caption=(msg.text or "")[:1024],
            posted_at=msg.date,
        )
        
        # 5. 写 .strm
        strm_path = write_strm(
            series_name=parsed.series_name, season=parsed.season, episode=parsed.episode,
            episode_id=episode_id,
            media_root=cfg.paths.media_root,
            proxy_url=f"http://{cfg.proxy.host}:{cfg.proxy.port}",
        )
        db.update_strm_path(episode_id, strm_path)
        new_count += 1
    
    # 可选：触发 Emby 扫库
    if new_count > 0 and cfg.emby.enabled:
        await emby.trigger_scan(cfg.emby.url, cfg.emby.api_key)
    
    return new_count
 
 
def _is_video(msg) -> bool:
    if not msg.file or not msg.file.mime_type:
        return False
    return any(msg.file.mime_type.startswith(p) for p in cfg.indexer.video_mime_prefixes)
```
 
### CLI
```bash
python -m tg_anime.indexer                       # 跑所有频道
python -m tg_anime.indexer --channel LoliHouse   # 跑单个
python -m tg_anime.indexer --limit 500           # 覆盖单次扫描上限
python -m tg_anime.indexer --dry-run             # 只解析，不写 DB 不写 strm
```
 
---
 
## 9. .strm 写入 (`strm.py`)
 
### Emby 期望的目录结构（剧集）
```
{media_root}/
└─ {series_name}/
   └─ Season {season:02d}/
      └─ {series_name} S{season:02d}E{episode:02d}.strm
```
 
### .strm 文件内容
**一行**，UTF-8，无 BOM：
```
http://127.0.0.1:8080/play/12345
```
 
其中 `12345` = `episodes.id`。
 
### Windows 文件名清洗
`series_name` 可能含 `:`、`?`、`*` 等非法字符，写盘前必须替换：
```python
ILLEGAL = r'[\\/:*?"<>|]'
def sanitize(name: str) -> str:
    return re.sub(ILLEGAL, "_", name).strip().rstrip(".")
```
 
### 函数签名
```python
def write_strm(series_name: str, season: int, episode: int,
               episode_id: int, media_root: Path, proxy_url: str) -> Path:
    series_dir = media_root / sanitize(series_name) / f"Season {season:02d}"
    series_dir.mkdir(parents=True, exist_ok=True)
    name = f"{sanitize(series_name)} S{season:02d}E{episode:02d}.strm"
    path = series_dir / name
    path.write_text(f"{proxy_url}/play/{episode_id}\n", encoding="utf-8")
    return path
```
 
---
 
## 10. 流代理 (`proxy.py`)
 
### 端点
 
#### `GET /play/{episode_id}`
- 查 DB 拿 `(channel, msg_id, file_size, mime_type)`，找不到 → 404
- 解析请求头 `Range: bytes=start-end`，缺省 = 全量
- 验证 `0 <= start <= end < file_size`，越界 → 416 `Requested Range Not Satisfiable`
- 调 Telethon：
  ```python
  msg = await client.get_messages(channel, ids=msg_id)
  if not msg or not msg.file:
      return 404
  
  async def chunker():
      async for chunk in client.iter_download(
          msg,
          offset=start,
          request_size=cfg.proxy.request_size,
      ):
          # iter_download 一次给一个大块，按 chunk_size 切小再 yield
          for i in range(0, len(chunk), cfg.proxy.chunk_size):
              piece = chunk[i:i+cfg.proxy.chunk_size]
              if bytes_sent + len(piece) > content_length:
                  piece = piece[:content_length - bytes_sent]
              yield piece
              bytes_sent += len(piece)
              if bytes_sent >= content_length:
                  return
  ```
- 响应头：
  - `Content-Type`: 从 DB 的 `mime_type`，默认 `video/mp4`
  - `Accept-Ranges: bytes`
  - 若有 Range（206）：`Content-Range: bytes {start}-{end}/{total}`，`Content-Length: {end-start+1}`
  - 若无 Range（200）：`Content-Length: {total}`
 
#### `GET /health`
```json
{ "ok": true, "telethon_connected": true, "episodes_indexed": 123 }
```
 
#### `GET /list?series=...&season=...`（可选）
返回 JSON，方便 debug。生产用 Emby UI。
 
### FastAPI 启动
```python
# proxy.py 末尾
if __name__ == "__main__":
    import uvicorn
    uvicorn.run("tg_anime.proxy:app", host=cfg.proxy.host, port=cfg.proxy.port, log_level="info")
```
 
### 关键注意
- **`StreamingResponse`** 必须接 async generator，**不要**包 `iter()` 同步迭代器
- **不要** `await disconnect()` 在 handler 里，client 是常驻进程的单例
- **headers 一旦发出就不能改**——所有 Range 校验必须在 `iter_download` 之前完成
- **chunk_size 64KB**：太大 → 首帧慢；太小 → 系统调用开销大。64KB 是经验值
- **request_size 必须是 4KB 倍数且 ≤ 1MB**：Telethon 限制
 
---
 
## 11. 周期任务 (`scheduler.py`)
 
```python
from apscheduler.schedulers.asyncio import AsyncIOScheduler
 
def start_scheduler(cfg):
    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        indexer.run,
        "interval",
        minutes=cfg.indexer.interval_minutes,
        next_run_time=datetime.now(),  # 启动立刻跑一次
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    return scheduler
```
 
---
 
## 12. 主入口 (`main.py`)
 
```python
async def main():
    cfg = load_config()
    setup_logging(cfg)
    db.init(cfg.paths.db_path)
    await get_client(cfg)  # 启动时验证 session
    start_scheduler(cfg)
    
    config = uvicorn.Config(
        "tg_anime.proxy:app",
        host=cfg.proxy.host,
        port=cfg.proxy.port,
        loop="asyncio",
        log_level="info",
    )
    server = uvicorn.Server(config)
    await server.serve()
 
if __name__ == "__main__":
    asyncio.run(main())
```
 
启动：
```bash
python -m tg_anime
```
 
---
 
## 13. 实施顺序（按这个顺序写，每步可独立验证）
 
### Step 1: 骨架 (30 分钟)
- 建目录结构
- `requirements.txt`, `config.yaml`, `config.py`（pydantic 或 dict 都行）
- `tg_client.py` 单例
- 验证：`python -c "import asyncio; from tg_anime.tg_client import get_client; from tg_anime.config import load_config; asyncio.run(get_client(load_config()))"` → 无报错
 
### Step 2: Parser + 测试 (1 小时)
- 写 `parser.py` 三个 pattern
- `tests/test_parser.py` 至少 10 个 case，pytest 全过
- 验证：`pytest tg_anime/tests/test_parser.py -v`
 
### Step 3: DB (30 分钟)
- `db.py`：建表 + 5 个核心函数（`init`, `get_or_create_series`, `insert_episode`, `get_max_msg_id`, `get_episode`, `update_strm_path`）
- 验证：手动 insert 一条 fake episode，再查出来
 
### Step 4: 单频道索引器（dry-run） (1 小时)
- `indexer.index_channel(channel, limit, dry_run=True)`：跑 1 个频道，控制台打出每条解析结果，不写 DB
- 验证：`python -m tg_anime.indexer --channel LoliHouse --limit 20 --dry-run`
- 期望：看到 ~20 条 "EP01", "EP02"... 输出
 
### Step 5: 索引器写 DB (30 分钟)
- 去掉 dry-run，走 DB 写入
- 验证：sqlite3 打开 anime.db，能看到 episodes 行
 
### Step 6: 流代理 (2 小时)
- `proxy.py`：实现 `/play/{id}` 含 Range 支持
- 验证 1：`curl -v http://127.0.0.1:8080/play/1 -o /tmp/test.mkv` 拿到完整文件（小心 200MB 别真下完）
- 验证 2：`curl -v -H "Range: bytes=0-1023" http://127.0.0.1:8080/play/1 -o /tmp/test.bin` 状态 206，文件 1024 字节
- 验证 3：VLC 打开 URL 能播放，**能拖动进度条**（这是 Range 的关键测试）
 
### Step 7: .strm 写入 (30 分钟)
- `strm.py`，indexer 调用它
- 验证：`D:\Anime\Yomi no Tsugai\Season 01\Yomi no Tsugai S01E01.strm` 存在，内容是 1 行 URL
 
### Step 8: Emby 验证 (15 分钟，用户做)
- Emby 控制台 → 媒体库 → 添加"剧集"库，路径 `D:\Anime`
- 扫描 → 看到剧集 → 点播放 → **成功播放即胜利**
 
### Step 9: 多频道 + 周期 (1 小时)
- `scheduler.py` 接上
- config 加 2-3 个频道
- 验证：日志显示每 15 分钟跑一次，新增数量稳定
 
### Step 10（可选）: 海报 + Emby API + 错误处理
- TMDB 刮削（如启用）
- Emby API 触发扫库
- FloodWait 退避
- 日志按天滚动
 
---
 
## 14. 边界 & 错误处理
 
| 情况 | 处理 |
|---|---|
| Session 文件缺失 | 启动报错，提示用户先跑 `search.py` 登录一次 |
| Session 失效（被吊销）| `iter_messages` 抛 `AuthKeyUnregistered` → 日志 + 拒绝服务（不要自动重新登录） |
| Telegram FloodWaitError | `except FloodWaitError as e: await asyncio.sleep(e.seconds + 1)`；记日志 |
| 文件被频道删了 | `get_messages` 返回 `None` → `/play` 返回 404 |
| 文件名解析失败 | 日志 `WARN`，跳过；不要让单条坏数据卡住整次扫描 |
| 同一集多个频道有 | 允许重复入库（不同 channel/msg_id），Emby 端会看到多个文件，用户选一个；**v1 不做去重**，v2 再说 |
| Windows 文件名非法字符 | `sanitize()` 替换为 `_` |
| 路径过长（>260 字符） | Windows 长路径模式：`\\?\` 前缀，或缩短 series_name；v1 截断到 80 字符 |
| 并发 `/play` 请求 | Telethon `TelegramClient` 内部有锁，多协程共享 client 是安全的；不要每请求新建 client |
| 客户端断开连接（用户暂停 → 长时间无响应）| `StreamingResponse` 会在客户端断开时取消 generator，正常清理；不需要特殊处理 |
| 大文件（>1GB） | 同上，Range + iter_download 天然支持，不需特别处理 |
| 浏览器嗅探 `Content-Type` | 务必从 DB 拿真实 mime_type，缺省 `video/mp4`，不要写 `application/octet-stream` |
 
---
 
## 15. 测试清单（实施者必须全部跑过）
 
### 单元
- [ ] `pytest tg_anime/tests/test_parser.py -v` 全绿
 
### 集成
- [ ] `python -m tg_anime.indexer --channel LoliHouse --limit 5 --dry-run` 输出 ≥ 3 条解析成功
- [ ] `python -m tg_anime.indexer --channel LoliHouse --limit 5` 完成后 `anime.db` 有 ≥ 3 行 episodes
- [ ] `D:\Anime\<某剧>\Season 01\*.strm` 存在 ≥ 3 个
 
### 端到端
- [ ] `python -m tg_anime` 启动无报错
- [ ] `curl http://127.0.0.1:8080/health` → `{"ok": true, ...}`
- [ ] `curl -v -H "Range: bytes=0-1023" http://127.0.0.1:8080/play/1` → 206 + 1024 字节
- [ ] VLC 打开 `http://127.0.0.1:8080/play/1` 能播放
- [ ] VLC 中拖动进度条 → 跳到对应位置（Range 正确工作）
- [ ] Emby 扫到剧集 → 在 Emby Web 中点播放成功
- [ ] 手机 Emby 客户端连上笔记本 Emby → 看到剧集 → 播放成功
- [ ] 周期任务跑一次，日志显示 "new=N"
 
---
 
## 16. 给手机端用户的说明（实施完后输出）
 
文档末尾写一段给 user：
 
> 装一个 Emby 客户端：
> - iOS 推荐 **VidHub**（连 Emby 模式）或 **Infuse 7**
> - Android 推荐 **官方 Emby for Android** 或 **Yamby**
>
> 在客户端里：
> 1. 服务器地址：`http://<笔记本局域网IP>:8096`
> 2. 用 Emby 管理员账号登录
> 3. 看到"Anime"媒体库，进去就能选剧播
>
> ⚠️ 笔记本必须保持开机 + 联网 + 挂代理（TG 流量走代理）。手机 / iPad 不需要挂代理。
 
---
 
## 17. 明确不做的事（v1 范围外）
 
- ❌ 字幕单独下载（字幕通常烧录在视频或 mkv 内嵌）
- ❌ 转码（透传原文件，Emby 客户端自己解码）
- ❌ 用户认证 / 多用户
- ❌ 内存 LRU 缓存（v1 直接每次拉 TG；v2 可加）
- ❌ 离线模式 / 笔记本关机时也能放（不可能，资源在 TG）
- ❌ 自动追新番（v1 用户手动改 config.channels；v2 接 AniList 日历）
 
---
 
## 18. 已知未解决问题（留给实施者写时再决定）
 
1. **Caption 在哪**：LoliHouse 频道是 `msg.file.name` 含信息，还是 `msg.text` 含信息？需 probe 一次：
   ```bash
   # 在 search.py 或新写 probe 脚本
   async for msg in client.iter_messages("LoliHouse", limit=10):
       print(msg.id, msg.file.name if msg.file else None, repr(msg.text)[:120])
   ```
2. **季编号**：很多番第二季叫 "Title S2" / "Title 2nd Season" / "Title 第二季"，**统一规范**留给 parser 实现者决策
3. **作品名跨语言**：LoliHouse 用英文 / 日文罗马音，国漫频道用中文。**v1 直接用频道给的名字当 series_name，不做翻译**；v2 接 AniList 做双语映射
 
---
 
**End of spec.** 实施者按本文档干，遇到本文未覆盖的歧义，**优先做最简实现**，记 TODO 注释，不要 over-engineer。