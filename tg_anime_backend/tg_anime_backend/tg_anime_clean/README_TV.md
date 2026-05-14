# tg_anime v0.3 — 影视板块（电影/电视 自动转存 + 播放）

## 简介

这一版加了 4 个后端接口和一个新的 App tab「影视」，自动把
Oscar4KBot 返回的夸克分享链接转存到你自己的夸克网盘，然后通过
OpenList 直接出流式 URL 播放。整个体验是：

> App 输关键词 → 几秒后看到候选 → 点「播放」 → 自动转存 + 解析 → ExoPlayer 开始放

## 0. 必备前提（应该已经 OK）

- ✅ Telethon session 已登录: `C:/Users/15797/.config/pansearch/tg.session`
- ✅ OpenList 跑在 http://127.0.0.1:5244，admin / `<your password>`
- ✅ OpenList 里挂了夸克，根目录是 `/quark`
- ✅ 夸克分享转存默认落点 `/quark/来自：分享/<新文件夹>`

## 1. 安装后端补丁

把以下 6 个 .py 文件复制到 `tg_anime\tg_anime\` 目录（覆盖同名文件）：

```
search.py               (新增 — 你早先给的 4K 资源爬虫，已对齐打包路径)
openlist_client.py      (新增 — OpenList HTTP 客户端)
quark_client.py         (新增 — 夸克转存 API 客户端)
tv_db.py                (新增 — 搜索结果缓存 + 转存去重表)
tv_router.py            (新增 — FastAPI 路由)
proxy.py                (改 — 挂载新的路由 + 初始化新表，其余不变)
```

确认依赖（应该都已经装着）：

```
httpx>=0.27       # 已是依赖
fastapi>=0.110    # 已是依赖
pydantic          # 随 fastapi
telethon>=1.34    # 已是依赖
```

如果是干净的 venv：

```powershell
cd C:\Users\15797\Documents\新建文件夹\tg_anime
.\venv\Scripts\activate    # 或者你 venv 的路径
pip install -r requirements.txt
```

## 2. 把 `tv:` 配置粘进你的 config.yaml

打开 `tg_anime\config.yaml`，把 `config_tv_section.yaml` 的内容
**整段粘在文件末尾**（注意保留 YAML 缩进）。

里面已经预填好了：

- `bot_username: "Oscar4KBot"`
- `openlist_url`, `openlist_user`, `openlist_password`
- `quark_cookie`（一整串，从你之前给我的 cookie 拼出来的）

⚠️ **不要 commit `config.yaml`**。Cookie 失效（通常 7-30 天）就拿不到资源，需要：
重新登录 https://pan.quark.cn → F12 → Application → Cookies → pan.quark.cn →
重新拼成 `name=value; name=value; …` 整串 → 替换 `quark_cookie` 的值。

## 3. 重启后端

```powershell
cd C:\Users\15797\Documents\新建文件夹\tg_anime
python -m tg_anime
```

启动日志里应该看到：

```
INFO ... start HTTP server @ 0.0.0.0:8080
INFO ... db: anime.db, tv tables initialized
```

## 4. 检查新接口

浏览器开 http://127.0.0.1:8080/docs，应该新增 4 条：

- `GET  /tv/search?kw=...`
- `POST /tv/play`
- `GET  /openlist/list?path=...`
- `GET  /openlist/url?path=...`

随便点 `/openlist/list?path=/quark` Try it out → 看见你网盘的内容就 OK。

## 5. 装新 APK

`tganime-v0.3-debug.apk` 直接装（应该会和原来的并存，因为 debug 包名是 `.debug`）。

底部多一个 **影视** tab。两个子页：

- **搜索**：输关键词（如 `沙丘 2`）→ 候选列表 → 点「播放」自动转存并跳到 ExoPlayer
- **浏览**：默认进 `/quark/来自：分享`，点文件夹下钻，点文件直接播

## 6. 数据流

```
[App 搜索]
    │ GET /tv/search?kw=沙丘+2
    ▼
[search.py 通过 Oscar4KBot 拿夸克链接]
    │ 写入 tv_hits 表（dedup by share_url）
    ▼
[App 显示 Hit 卡片，点「播放」]
    │ POST /tv/play  {hit_id: N}
    ▼
[quark_client 查 hit → 已转存？]
    ├─ 是: 直接 openlist.get_raw_url(main_file_path) → 返回
    └─ 否:
        ├─ get_share_token(pwd_id, passcode)
        ├─ list_share_root → fid_list
        ├─ save_share → task_id
        ├─ wait_task (轮询 quark task API 直到 status=2)
        ├─ openlist.refresh_path("/quark/来自：分享")  # 强制刷新
        ├─ openlist.list_path(<新文件夹>) → 找最大的视频文件
        ├─ 写入 tv_transfers 表（hit_id ↔ openlist_path）
        └─ openlist.get_raw_url(main_file_path) → 返回 CDN 直链
    ▼
[ExoPlayer 用返回的 URL 播放]
```

## 7. 常见问题排查

| 症状 | 排查 |
|---|---|
| `/tv/search` 返回空 | 看后端日志，可能 Oscar4KBot 没认识你（用 telethon 给 bot 发一次消息确认）|
| `/tv/play` 502 quark transfer failed | cookie 失效。F12 重新捞 cookie，替换 config.yaml 里的 `quark_cookie` |
| `/tv/play` 成功但播不出来 | OpenList 的夸克挂载坏了。后台 → 存储 → 夸克 → 测试连接 |
| 找到的是子文件夹不是视频 | 当前 heuristic 是"取顶层最大视频"，找不到再下钻一层；如果资源嵌套更深，会失败，App 里换走「浏览」tab 手动点 |
| 同一资源点了两次都重新转 | 不会。`tv_transfers` 表按 `hit_id` 去重，第二次直接取已转的 |

## 8. 留着以后做的

- 转存的"主文件"挑选逻辑很 naive — 对剧集（多集）目前只播第一集那种最大文件
- 没有删除/取消转存的 UI
- 没有把 OpenList token 过期重试封进 ExoPlayer 的 DataSource（30 分钟以上的电影第二次拖动可能 401，目前重新点播放即可）
- 没有支持其它网盘（阿里/115/百度），需要再写各家的 client
