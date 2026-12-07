---
name: video-music-downloader
description: "当需要下载 YouTube 或 Bilibili 视频、提取 MP3/FLAC 音频、获取 B 站 Hi-Res/Atmos 音轨、抓取并封装 B 站弹幕、合并多分 P，或下载 yt-dlp 不认识的点播站点（如 missav 一族）时使用。通过统一包装器自动处理凭据隔离、进程内高规格选流、aria2c 多连接、直链解析与黑名单；字幕制作交给 live-bilingual-subtitles。"
---

# Video / Music Downloader

只负责媒体下载、音频提取、分 P 合并与 B 站弹幕封装；不负责 ASR、翻译或双语字幕制作（交给 `live-bilingual-subtitles`）。

## 常用入口（PowerShell）

本机约定：`$PY = "C:/Users/kangdy/.dsh/binaries/python/versions/3.13.12/python.exe"`；`$S = "C:/Users/kangdy/.dsh/skills/video_music_downloader/scripts"`；默认落盘根目录 `D:/Users/kangdy/Downloads/video-downloads`。

### 1. 先探测分 P 与时长（不下载媒体）

```powershell
& $PY $S/download.py --probe "https://www.bilibili.com/video/BV1Gv4y1X7j3"
```

### 2. 下载视频（默认 MKV、aria2c 多连接、B 站自动选最高音画质并挂弹幕）

```powershell
# 单视频 / 指定单 P（?p=N 不可与 %(playlist_index) 同用）
& $PY $S/download.py -o "D:/Users/kangdy/Downloads/video-downloads/%(title)s.%(ext)s" "<URL>"

# B 站只要纯音画、不挂弹幕轨
& $PY $S/download.py --no-danmaku -o "D:/Users/kangdy/Downloads/video-downloads/%(title)s.%(ext)s" "<B站 URL>"

# missav 一族点播页：直接交页面 URL，自动解析 m3u8 + Referer + 标题，勿手拼 m3u8
& $PY $S/download.py "https://missav.ws/..."
```

### 3. 整部合集 / 多分 P 一键下载与无损合并

```powershell
# 自动建合集目录并注入 pNN 命名（只下指定范围：--parts 3-5 或 --parts 1,3-4）
& $PY $S/download.py --parts "<合集 URL>"

# 下完并挂好弹幕后无损流复制合并成 <标题>.merged.mkv（分 P 原件保留，流不一致拒绝合并）
& $PY $S/download.py --parts --merge-parts "<合集 URL>"

# 离线直接合并已下好的目录（不联网、不读凭据）
& $PY $S/download.py --merge-parts "D:/Users/kangdy/Downloads/video-downloads/<合集目录>"
```

### 4. 提取交付级音频（MP3 / FLAC，始终用最佳可用音源）

```powershell
& $PY $S/download.py -f "bestaudio/best" -x --audio-format mp3 --audio-quality 0 -o "D:/Users/kangdy/Downloads/video-downloads/%(title)s.%(ext)s" "<URL>"
& $PY $S/download.py -f "bestaudio/best" -x --audio-format flac -o "D:/Users/kangdy/Downloads/video-downloads/%(title)s.%(ext)s" "<URL>"
```

### 5. 拉取 YouTube 字幕（不下载视频）

```powershell
# 枚举可用字幕
& $PY $S/download.py --list-subs --skip-download "<YouTube URL>"

# 拉人工字幕；无人工字幕再改用 --write-auto-subs --sub-langs "en-orig"（勿加 player_client=android，否则丢失逐词时间戳）
& $PY $S/download.py --skip-download --write-subs --sub-langs "en.*" --sub-format vtt -o "<目录>/%(id)s.%(ext)s" "<YouTube URL>"
```

### 6. 给已有视频补挂 B 站弹幕

```powershell
& $PY $S/danmaku.py attach --video "<视频.mkv>" --bvid BV1xxxxxx --page 1   # 或 --ep-id / --cid / --from-url
& $PY $S/danmaku.py attach --video "<视频.mkv>" --ep-id 68540 --merge-sub "<字幕.ass>" --replace
```

### 7. B 站登录态体检与 Chrome 同步

```powershell
& $PY $S/cookies.py check                # 检查登录态与 SESSDATA 剩余天数
& $PY $S/cookies.py harvest              # 从 --remote-debugging-port=9222 的 Chrome/Brave 同步 B 站登录态
& $PY $S/cookies.py export --output cookies_bilibili.txt --domain bilibili.com
```

## 默认行为与红线

- **统一走包装器**：生产下载一律走 `scripts/download.py`，不绕过凭据隔离、进程内高规格选流或黑名单 `match_filter`。
- **多分 P 必保唯一名**：完整多 P 链接默认处理全部 P，不得默默只下第一 P；多 P 用 `--parts` 或带 `%(playlist_index)02d`，单 P（含 `?p=N`）不要套 `%(playlist_index)`。
- **不跑全片解码校验**：常规下载以 yt-dlp 正常退出 + 自动 `ffprobe` 规格回验为准，不对成品例行跑 `ffmpeg -f null -`。
- **凭据安全**：不把 Cookie 内容写入对话、日志或文档；YouTube 不维护共享长期 Cookie，仅具体单视频遇到登录验证时用 `browser-auth/youtube.json` 在内存重试一次（`--no-cookies` 可禁用）。
- **直连绕过系统代理**：需要强制直连（如 Clash 关闭但系统代理仍在）时，传单 token `--proxy=`（全链路生效）。

## 提效工具速查

详细认证链、代理/aria2 边界、分 P 合并与弹幕参数见 [references/guide.md](references/guide.md)：

| 脚本 | 作用 |
|---|---|
| [scripts/download.py](scripts/download.py) | 统一入口：aria2c 多连接、`--probe`、B 站进程内高规格选流（单/多 P 通用）+ `ffprobe` 回验、离线 AV↔BV 黑名单、YouTube 单视频内存凭据重试 |
| [scripts/cookies.py](scripts/cookies.py) | B 站登录态体检/保活（`keepalive.cmd` 计划任务调用）+ 纯 Python Chrome CDP 同步与导出 |
| [scripts/merge_parts.py](scripts/merge_parts.py) | `--parts` / `--merge-parts` / `--merge-title` 合集自动建目录、流签名比对与无损 concat + 章节合并 |
| [scripts/danmaku.py](scripts/danmaku.py) | B 站弹幕 XML → DanmakuFactory ASS → ffmpeg 封装 MKV（支持 `--merge-sub` 与中文路径暂存） |
| [scripts/resolve_stream.py](scripts/resolve_stream.py) | 已登记点播站点（missav 一族）页面 URL → m3u8 直链解析 |
