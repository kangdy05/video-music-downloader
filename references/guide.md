# 下载器运行与维护指南

本页记录认证链、网络/代理边界、分 P 合并、弹幕封装与直链解析的当前实现规则；常用命令见 [SKILL.md](../SKILL.md)。

## 1. 环境与工具位置

- **Python / yt-dlp**：`C:/Users/kangdy/.dsh/binaries/python/versions/3.13.12/python.exe`；`download.py` 优先从技能目录 `runtime/` 加载隔离的 `yt-dlp`、`yt-dlp-ejs` 与 `curl_cffi`，不修改共享 Python 包
- **FFmpeg / ffprobe**：`C:/Users/kangdy/.dsh/binaries/ffmpeg`（未指定 `--ffmpeg-location` 时自动注入）
- **aria2c**：`C:/Users/kangdy/.dsh/binaries/aria2/aria2c.exe`（缺失时退回 PATH 查找）
- **DanmakuFactory CLI**：`C:/Users/kangdy/.dsh/binaries/DanmakuFactory-CLI/DanmakuFactory_REL1.70CLI.exe`
- **Node.js**：YouTube 下载与 `--probe` 自动探测 `node` 并注入 `--js-runtimes`，使用本地 `yt-dlp-ejs` 求解挑战（不再默认联网拉取 `--remote-components ejs:github`）

## 2. 认证、保活与凭据隔离

### Bilibili（5 来源回退链）

`download.py` 与 `--probe` 统一由 [cookies.py](../scripts/cookies.py) 按以下优先级解析并生成进程私有临时副本（退出自动清理）：

1. 显式 `--cookies <路径>`
2. `scripts/cookies_bilibili_account.json`（自有主来源，由 `cookies.py harvest` 维护）
3. `scripts/cookies_bilibili.txt`
4. `%USERPROFILE%/.bili-ai/credentials.json`（可选补充）
5. `%DSH_HOME%/browser-auth/bilibili.json`（可选补充）

- 对 JSON（扁平 dict 与 Playwright `cookies` 数组均支持）自动转 Netscape；首个 `nav` 校验为 `VALID` 的来源立即采用。全部非 `VALID` 时退回最高优先级的可解析来源并告警（网络异常 `UNKNOWN` 不误判为 Cookie 失效）。
- **计划任务保活**：Windows 计划任务 `BiliDownloader-Keepalive` 每日执行 `scripts/keepalive.cmd`（即 `cookies.py check --auto --quiet`），在失效或 SESSDATA 剩余 ≤14 天时自动尝试从调试端口 Chrome（`::1` / `127.0.0.1` / `localhost:9222`）同步最新登录态，不新建标签页。
- **手动启动调试端口浏览器**（需先征得用户同意关闭现有实例，不强杀）：
  ```powershell
  & "C:/Program Files/BraveSoftware/Brave-Browser/Application/brave.exe" --remote-debugging-port=9222 --user-data-dir="C:/Users/kangdy/AppData/Local/BraveSoftware/Brave-Browser/User Data" --no-first-run
  & "C:/Users/kangdy/.dsh/binaries/python/versions/3.13.12/python.exe" "C:/Users/kangdy/.dsh/skills/video_music_downloader/scripts/cookies.py" harvest
  ```

### YouTube

- 公开视频默认不带 Cookie，仅用 Node/EJS 求解挑战；不使用共享 `cookies_youtube.txt`。
- 仅当**单条具体视频**（非 `-a`/`--batch-file`、URL 不含 `list=`）发生认证/403 失败时，自动读取 `browser-auth/youtube.json` 在内存中重试一次（不连接 Chrome CDP；传 `--no-cookies` 可禁止回退）；批处理/播放列表拒绝自动重放。

## 3. 多连接下载（aria2c）、代理与选流

- **aria2c 多连接**：默认将 `http`/`https` 整文件传输映射给 `aria2c`（使用 yt-dlp 集成默认参数）；m3u8/dash 分片仍走 yt-dlp 原生下载器。调用方显式指定 `default`/`http`/`https` 外部下载器时让位；`DSH_ARIA2=0` 可关闭并退回原生。aria2c 缺失时退回原生，传输中途失败按下载失败报错（退出码非 0）。
- **代理与强制直连**：不传 `--proxy` 时跟随系统代理；需要强制直连绕过 Windows 注册表代理时传单 token `--proxy=`（避免 PowerShell 吞空串），`download.py`、`cookies.py`、`danmaku.py`、`resolve_stream.py` 全链路均显式使用 `ProxyHandler({})` 绕过系统代理。
- **B 站进程内高规格选流**：未传自定义 `-f` 时，在 `YoutubeDL` 进程内直接对每个条目（单 P 与多 P 均生效）按 **8K > 杜比视界 > HDR > 4K > 1080P+ > 分辨率/帧率/码率** 与 **Dolby Atmos (`30250`) > Hi-Res FLAC (`30251`) > 高码率音轨** 选流，无额外子进程探测开销；下载后用 `ffprobe` 打印单行规格摘要并在出现实际降级时告警（已归一化 `mp4a`=`aac` 等编码别名，不改变退出码）。
- **离线黑名单**：`scripts/blocklist.txt` 可选（设 `VIDEO_DOWNLOADER_REQUIRE_BLOCKLIST=1` 启用缺失即拒绝）；支持 AV/BV 及 `bilibili:`/`youtube:` 命名空间，离线确定性展开 AV→BV，在直链快检与 `YoutubeDL` `match_filter` 两处不可绕过拦截。

## 4. 分 P 一键下载与无损合并（`merge_parts.py`）

- `--parts [RANGE]`：无 `-o` 时自动注入 `-P "D:/Users/kangdy/Downloads/video-downloads"` 与 `-o "%(playlist_title)s/%(playlist_title)s.p%(playlist_index)02d.%(ext)s"`（仅多 P 注入，单 P 跳过）。`--parts 3-5` / `--parts 1,3-4` 覆盖旧 `--playlist-items`；裸 `--parts` 保留已有范围参数并告警。只接受恰好 1 个 URL。
- `--merge-parts [DIR]`：裸开关在下载成功并完成单集弹幕封装后合并本次产出；传已存在目录时离线直接合并 `<前缀>.pNN.<ext>`。`--merge-title <名>` 覆写输出名（默认 `<标题>.merged.mkv`，纯音频沿用共同扩展名）。
- **无损流复制硬边界**：逐 P 比对视频编码/宽高/像素格式/帧率档与音频编码/采样率/声道数，任意不一致即拒绝合并（退出码 3）并打印显式转码命令，绝不静默转码；分 P 原件一律保留；mkv/mp4/m4a/mov/webm 自动写入分 P 章节。
- **退出码**：`0` 成功 / `1` 下载或解析失败 / `2` 用法错误（非法范围、不存在目录、缺参、无参数） / `3` 合并失败。

## 5. 弹幕封装（`danmaku.py`）

- B 站视频下载成功后默认自动调用 `danmaku.py attach --replace`（`--no-danmaku` 关闭；纯音频跳过；失败仅告警、不改下载退出码）。
- 子命令：`fetch`（抓 XML）、`to-ass`（调 DanmakuFactory，必填 `--width/--height`）、`mux`（ffmpeg `-c copy` 封进 MKV）、`attach`（三步合一）。来源四选一：`--ep-id` / `--bvid`（配 `--page`）/ `--cid` / `--from-url`。
- 常用开关：`--merge-sub <ass|ssa|srt>` 将台词与弹幕并入同一字幕轨实现同屏显示；`--blockmode <如 L2R-TOP-SPECIAL>` 屏蔽指定类型；`--workdir <目录>` 保留中间 XML/ASS；`--no-default` 取消默认/强制轨道标记；`--replace` 原地原子替换（配 `--backup` 留 `.bak`）。
- Windows 非 ASCII 路径自动在同盘建 ASCII 暂存目录硬链接处理后 `os.replace` 搬回；重复封装自动替换同名弹幕轨（默认 `弹幕`），保持幂等。

## 6. 站点直链解析（`resolve_stream.py`）

- 仅接手登记主机名表 `MISS_HOSTS`（missav 一族），其余站点原样交 yt-dlp；顺序在参数解析后、黑名单前。解析失败以退出码 1 硬失败。
- 仅补全调用方未指定的参数：`--referer`、解析走通的 `--proxy`、`-N 8`、`--downloader m3u8:native`（绕过 ffmpeg 拒收 `.jpeg` 分段后缀）、`--replace-in-metadata` 真实标题与默认落盘目录；批处理 `-a` 内 URL 不改写。`--download-sections` 依赖 ffmpeg，此链路不可用。

## 7. 离线验证

升级 `yt-dlp` 后先运行以下 smoke 校验真实下载器分派与 `aria2` 集成：

```powershell
& "C:/Users/kangdy/.dsh/skills/video_music_downloader/tests/smoke/run.cmd"
```
