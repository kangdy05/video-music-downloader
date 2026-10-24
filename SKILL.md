---
name: video-music-downloader
description: "当需要下载 YouTube 或 Bilibili 视频、提取 MP3 音频、获取 B站 Hi-Res 音频时使用。通过下载包装器处理凭据、选流与黑名单；字幕生成和批次编排交给 bilingual-subtitle。"
---

# Video / Music Downloader

只负责媒体下载、音频提取及下载侧校验，不负责 ASR、翻译或字幕流水线。

## 导览与决策树

1. 拿到链接 → 先探测分P与时长，再确认用户所需范围。
2. 要视频 → 使用下载入口；默认封装与单流例外见[下载契约](scripts/README.md#视频封装)。
3. 要 MP3 / FLAC → 使用[音频入口](scripts/README.md#音频交付契约)，不牺牲交付音源质量。
4. 要字幕枚举/获取 → 读[字幕获取契约](scripts/README.md#youtube-字幕获取契约)；android 不是所有媒体下载的强制条件。
5. 要生成字幕或下载后转写、翻译、封装 → 调用 bilingual-subtitle 技能，不在此编排。
6. Cookie / 代理 / 续传异常 → 按需读下面的参考文档。

## 确定性入口（PowerShell）

以下 URL 是可替换的任务输入示例；输出模板是运行时产物命名规则，不是已有文件。

### 先探测，不下载媒体

```powershell
& "C:/Users/kangdy/.dsh/binaries/python/versions/3.13.12/python.exe" "C:/Users/kangdy/.dsh/skills/video_music_downloader/scripts/download.py" --probe "https://www.bilibili.com/video/BV1Gv4y1X7j3"
```

探测会联网读取元数据，不是离线健康检查。范围、标题截断和解析限制见[模块 README](scripts/README.md#探测与范围)。

### 下载视频

```powershell
& "C:/Users/kangdy/.dsh/binaries/python/versions/3.13.12/python.exe" "C:/Users/kangdy/.dsh/skills/video_music_downloader/scripts/download.py" -o "D:/Users/kangdy/Downloads/video-downloads/%(title)s.p%(playlist_index)02d.%(ext)s" "https://www.bilibili.com/video/BV1Gv4y1X7j3"
```

此例用于完整多分P链接。单P链接不可照抄 playlist_index 模板，按[范围与唯一命名](scripts/README.md#范围与唯一命名)选模板；不得默默只下载第一P。

## 红线

- 生产下载统一使用[包装器](scripts/download.py)，不绕过凭据隔离、选流审计或黑名单。
- 不把下载成功当成高级音画质可用或完成验收；自动规格回验仅对 B站、可能跳过且不改变下载退出码，边界见[下游输出接口](scripts/README.md#下游输出接口)。
- 不用文件长度证明下载完整；续传只信当前下载器台账语义，见[下载通路](references/download-path.md)。
- 不把逃生门当成高价值素材的必需配置；默认行为与参数只读实现。
- 不将 Cookie 内容写进对话或日志，不维护共享 YouTube 长期 Cookie。
- 下游缓存、字幕成品、清理与调度属于 bilingual-subtitle，不在此复制其参数或实现。

## 已退休的一键字幕入口

原“一键脚本”已退休 → [history 归档索引](history/README.md) → 现在用 bilingual-subtitle 技能。
原文件只为避免打断在途流程暂留，不是现行入口，勿新增调用。

## 按需加载

| 需求 | 文档 |
|---|---|
| 目录拓扑、职责、不变量 | [APPENDIX](APPENDIX.md) |
| CLI、音质、分P、输出与字幕获取契约 | [scripts/README](scripts/README.md) |
| Cookie、CDP 与依赖定位 | [认证参考](references/authentication.md) |
| 协议替换、台账、回退、代理与验证方法 | [下载通路](references/download-path.md) |
