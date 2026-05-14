# tg_anime — TG 字幕组频道 → Emby 流式入库

把 Telegram 字幕组频道里的视频当作本地媒体库给 Emby 用。
**视频字节永不落硬盘**：Emby 读 `.strm` → `.strm` 指到本机 FastAPI 流代理 → 代理用 Telethon `iter_download` 实时回源。

```
[TG 频道] ── Telethon 扫 ──> [SQLite 索引] ──> [.strm 文件] ──> Emby 扫库
                                                                  ↑
                                                       播放请求 (含 Range)
                                                                  ↓
                                                  [FastAPI 流代理 :8080]
                                                                  ↓
                                                          [TG 服务器]
```

## 1. 安装

```powershell
# Windows PowerShell（推荐 Python 3.10+）
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## 2. 配置

编辑根目录的 `config.yaml`：

- `telethon.session_path`：你已经登录好的 Telethon session 文件路径。  
  默认 `C:/Users/15797/.config/pansearch/tg.session`，如不存在会回退到 `./tg.session`，再回退失败就报错（不会交互式登录）。
- `channels`：字幕组频道用户名列表（不带 `@`）。先放 1 个跑通，再加。
- `paths.media_root`：Emby 扫库的根目录，`.strm` 都写到这里。例如 `D:/Anime`。
- `paths.data_dir`：SQLite 元数据存放位置（会自动建）。
- `proxy.port`：流代理端口（默认 `8080`）。

## 3. 跑通顺序（按这个来，每步可独立验证）

### Step A — Parser 单测（不需要 TG）
```powershell
.\.venv\Scripts\python -m pytest tg_anime/tests/test_parser.py -v
```

### Step B0 — 先查清楚要扫的频道的 **真实 @用户名**
字幕组的 TG 频道用户名常常跟字幕组名不一致（比如不是 `@LoliHouse` 而是 `@LoliHouseSubs` 之类）。先列出你**已订阅**的所有频道：

```powershell
.\.venv\Scripts\python -m tg_anime.indexer --list-dialogs
```

输出形如：
```
KIND     @USERNAME                        TITLE
--------------------------------------------------------------------------------
channel  @LoliHouseSubs                   LoliHouse 字幕组
channel  @MingY_Subs                      喵萌奶茶屋
group    @some_group                      ...
```

把 `@USERNAME` 那列里你想扫的字幕组名字（**不带 @**）填到 `config.yaml` 的 `channels:` 列表，或下一步的 `--channel`。

### Step B — 单频道 dry-run（验证 session 可用 + 解析正确）
```powershell
.\.venv\Scripts\python -m tg_anime.indexer --channel LoliHouseSubs --limit 20 --dry-run
```
（把 `LoliHouseSubs` 换成 Step B0 里查到的真实用户名）。看到 `DRY channel=... msg=... series='...' S01E07 quality=[...]` 即成功。

如果报 `Channel @xxx does not exist on Telegram` → 用户名拼错了，回 Step B0 再核对一次。  
如果报 `Channel @xxx is private or you have not joined it` → 你没加入该频道，先在 Telegram 客户端里加入。

### Step C — 真扫，写 DB + .strm
```powershell
.\.venv\Scripts\python -m tg_anime.indexer --channel LoliHouse --limit 20
```
检查：
- `{data_dir}/anime.db` 里 `episodes` 表有数据
- `{media_root}/<某剧>/Season 01/*.strm` 已生成

### Step D — 启动流代理 + 周期任务
```powershell
.\.venv\Scripts\python -m tg_anime
```
另一窗口：
```powershell
curl http://127.0.0.1:8080/health
# {"ok": true, "telethon_connected": true, "episodes_indexed": N}

curl -v -H "Range: bytes=0-1023" http://127.0.0.1:8080/play/1 --output test.bin
# 期望状态 206，文件大小 1024 字节
```

### Step E — VLC 验证（关键：拖进度条要正常 = Range 工作）
VLC → 媒体 → 打开网络串流 → `http://127.0.0.1:8080/play/1` → 拖动进度条到中段，应能立刻跳过去播。

### Step F — Emby 接入
Emby Web → 控制台 → 媒体库 → 添加"剧集"库，路径填 `paths.media_root` 设置的目录 → 扫描 → 在媒体库里看到剧集 → 点播放即可。

## 4. CLI 速查

| 命令 | 作用 |
|---|---|
| `python -m tg_anime.indexer --list-dialogs` | 列出你订阅的频道 + 真实 @用户名 |
| `python -m tg_anime.identify --channel X --limit 500` | **只读诊断**：扫频道、看 parser 命中率 / 剧集分组 / 字幕组前缀分布 |
| `python -m tg_anime.indexer --dry-run` | 解析所有频道，不写盘 |
| `python -m tg_anime.indexer --channel X --limit 50` | 扫单频道 50 条 |
| `python -m tg_anime.indexer` | 扫所有 `config.channels` 一次 |
| `python -m tg_anime.proxy` | 仅启动流代理（不带 scheduler） |
| `python -m tg_anime` | 启动代理 + 周期 indexer（生产用） |
| `python -m tg_anime.demo_acgn "剧名"` | v2 验证：调 search.acgn.es 搜剧 → 打印本机代理 URL |

### 代理端点

| 路径 | 说明 |
|---|---|
| `GET /health` | 心跳 + 已索引集数 |
| `GET /list?series_id=&season=&limit=` | 列出 DB 中的集（v1 用） |
| `GET /play/{episode_id}` | 流播：按 DB 中的 episode id（v1 用） |
| `GET /by_link/{channel}/{msg_id}` | 流播：按 (channel, msg_id)，**不查 DB**（v2 demo 用） |

## 5. 文件结构

```
tg_anime/
├─ __init__.py
├─ __main__.py        # python -m tg_anime
├─ config.py          # 加载 config.yaml
├─ tg_client.py       # Telethon 单例
├─ db.py              # SQLite schema + CRUD
├─ parser.py          # 文件名 → (series, season, episode, quality)
├─ strm.py            # .strm 写入（含 Windows 文件名清洗）
├─ indexer.py         # 扫频道 → DB → .strm
├─ proxy.py           # FastAPI 流代理（Range 支持）
├─ scheduler.py       # APScheduler 周期任务
├─ main.py            # 进程入口：代理 + 调度
├─ emby.py            # （可选）触发 Emby 扫库
├─ tmdb.py            # （可选）TMDB 海报
└─ tests/
   └─ test_parser.py  # 15 个 pytest case，必须全过
```

## 6. v1 范围外（明确不做）

- ❌ 字幕单独下载（字幕在 mkv 内嵌或烧录）
- ❌ 转码
- ❌ 用户认证 / 多用户
- ❌ 内存 LRU 缓存（v1 每次拉 TG）
- ❌ 同一集多频道去重（允许重复入库，Emby 端二选一）
- ❌ 自动追新番（用户手动改 `config.channels`）

## 7. 故障速查

| 现象 | 处理 |
|---|---|
| 启动报 `Session file missing` | `config.yaml` 里 `session_path` 路径不对，或要先用 `search.py` 跑一次完成登录 |
| 启动报 `Session exists but not authorized` | session 被吊销，需重新登录 |
| Indexer 大量 `unparseable` 日志 | 文件名 pattern 没覆盖到，看 `parser.py` 加 case 并补 unit test |
| `/play` 报 404 | 该 `episode_id` 已被频道删除或 DB 没这条 |
| VLC 拖进度条卡死 | 检查 `curl -H "Range: bytes=1000000-2000000" ...` 是否返回 206 |
| Emby 扫不到剧 | 路径权限问题，或 `.strm` 还没写出来；先看 `{media_root}` 下有没有目录 |

## 8. 给手机/iPad 用户的说明

装 Emby 客户端：
- iOS：**VidHub**（连 Emby 模式）或 **Infuse 7**
- Android：**官方 Emby for Android** 或 **Yamby**

客户端里：
1. 服务器地址：`http://<笔记本局域网IP>:8096`
2. 用 Emby 管理员账号登录
3. 进 Anime 媒体库 → 选剧 → 播放

⚠️ 笔记本要保持开机 + 联网 + TG 流量走代理。手机/iPad 不需要挂代理。
