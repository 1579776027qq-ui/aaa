# TG Stream — Android 客户端

一个对接 [tg-stream] 后端的原生安卓 App：浏览你 Telegram 账号里的聊天/频道、列出其中的视频、并在线流式播放（HTTP Range 边下边播）。

- 100% Kotlin + Jetpack Compose（Material 3）
- 播放器：AndroidX **Media3 / ExoPlayer**
- 网络：Retrofit + OkHttp + kotlinx.serialization
- 图片/缩略图：Coil

## 功能

- **服务器设置**：首次启动填写后端地址（例如 `192.168.1.10:8766`），自动测试连接，地址持久化保存。
- **聊天列表**：顶部显示当前登录的 TG 账号，支持按名称/用户名筛选。
- **视频列表**：缩略图 + 文件名 + 大小 + 时长 + 日期，下拉到底自动加载更多。
- **播放页**：ExoPlayer 全屏播放，支持拖动进度（依赖后端的 Range 流）。

## 对接的后端接口

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/me` | 当前登录账号 |
| GET | `/api/chats?limit=200` | 聊天/频道列表 |
| GET | `/api/chat/{chatId}/videos?limit=&offset=` | 某聊天的视频列表 |
| GET | `/thumb/{chatId}/{msgId}` | 视频缩略图 |
| GET | `/stream/{chatId}/{msgId}` | 视频流（支持 HTTP Range） |

后端默认端口为 `8766`，且接口无鉴权。App 内的地址可随时在「设置」里修改。

## 构建 APK

需要 JDK 17 和 Android SDK（platform 34、build-tools 34.0.0）。

```bash
# 1. 指定 SDK 路径（或在 Android Studio 里打开会自动生成 local.properties）
echo "sdk.dir=/path/to/Android/Sdk" > local.properties

# 2. 构建 debug APK
./gradlew assembleDebug
# 产物：app/build/outputs/apk/debug/app-debug.apk

# 或构建 release（未签名）
./gradlew assembleRelease
```

也可以直接用 **Android Studio** 打开本目录，等 Gradle 同步完成后点 Run。

## 备注

- 后端走的是局域网内的明文 HTTP，App 已在 `network_security_config.xml` 中允许明文流量。
- `minSdk = 24`（Android 7.0），`targetSdk = 34`。
- 手机和后端需在同一网络；若后端在公网/内网穿透，填写对应的可达地址即可。

[tg-stream]: 你的 Telegram 个人视频流后端（FastAPI）
