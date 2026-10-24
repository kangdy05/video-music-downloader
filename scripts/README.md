# 下载模块契约

本文件定义调用方可依赖的当前接口。参数支持以 [download.py](download.py) 与 yt-dlp 解析器为准；多连接默认值以 [parallel_http_fd.py](parallel_http_fd.py) 为唯一来源。
命令均为 PowerShell；URL 为任务输入示例，输出模板为运行时命名规则，不是现存文件。

## 探测与范围

- 调用 download.py 的 `--probe` 加 URL：请求非扁平条目元数据，按本次成功解析的 JSON 报告条数、逐条标题/时长与总时长，不下载媒体；会联网。
- 取得部分 JSON 时不检查子进程退出码，探测仍**可能返回 0**；报出的条数与总时长只反映本次解析结果，不证明清单完整。
- `pNN` 按本次返回列表从 1 编号，是**本次返回的序号**；做了范围筛选后不等于原始分P号，禁止据此反推或重建 `?p=N`。
- probe 不使用 flat-playlist；B站通过技能 Cookie 的安全临时副本读取，不等同于完整下载路径的凭据恢复/登录审计。
- probe 标题固定取**前 54 字符**；格式宽度 56 只是排版最小宽度，不是截断长度。长公共前缀可导致显示相同，不代表真实同名；用完整元数据确认名称。
- probe 位置参数解析是“非横线开头即 URL”。避免在其命令中追加带独立值的选项（值会误判为 URL）；需要上下文参数时用 `--proxy=`、`--playlist-items=3` 这类单 token 写法。
- 不带范围限制时，完整 B站多P链接处理所有分P，不只第一P。
- `?p=N` 是 URL 层单P收窄；`--playlist-items`、`--playlist-start`、`--playlist-end` 由 yt-dlp 做条目选择，最终下载与选流均接受。
- 黑名单预检不套用用户 playlist 限制，以免漏审；不要把审计上下文参数集合当成最终下载白名单。

## 范围与唯一命名

- 所有条目必须有唯一输出名；相同 title 不保证安全，不声称包装器会无条件自动追加分P号。
- 完整多P链接可用 `D:/Users/kangdy/Downloads/video-downloads/%(title)s.p%(playlist_index)02d.%(ext)s`。
- `?p=N` 与 `%(playlist_index)02d` 不可同用：单视频缺该字段，会输出 NA。单P用 `D:/Users/kangdy/Downloads/video-downloads/%(title)s.%(ext)s`；若标题不唯一，由调用方显式为该P指定独立名称。
- 下游按文件 stem 建缓存时也须保证唯一；本模块不管理下游缓存与清理。

## 视频封装

默认视频合并容器为 MKV；包装器仅在调用方未指定合并格式时注入该选择。FFmpeg 合并使用流复制，不承诺显式转码命令无损。
只选单路视频或音频流时没有合并动作，不保证得到 MKV；多路选流仍可合并。不要用单流选择测试默认视频合并契约。
B站高级视频及 Atmos / Hi-Res 流是否可选取决于源与账号权限；优先级和格式 ID 只在 download.py 的选流实现中维护，不在文档复制。

## 音频交付契约

用户要的 MP3 / FLAC 是交付物：使用最好可用音源，不为省流量降规格。仅纯喂 ASR、用完即弃的输入才允许降规格；本模块不定义 ASR 采样参数。
FLAC 容器不能把有损源恢复为无损音质；MP3 从有损源转换会发生有损到有损重编码，这是实际质量事件，不是审计误报。

### MP3

```powershell
& "C:/Users/kangdy/.dsh/binaries/python/versions/3.13.12/python.exe" "C:/Users/kangdy/.dsh/skills/video_music_downloader/scripts/download.py" -f "bestaudio/best" -x --audio-format mp3 --audio-quality 0 -o "D:/Users/kangdy/Downloads/video-downloads/%(title)s.p%(playlist_index)02d.%(ext)s" "https://www.bilibili.com/video/BV1Gv4y1X7j3"
```

### FLAC

```powershell
& "C:/Users/kangdy/.dsh/binaries/python/versions/3.13.12/python.exe" "C:/Users/kangdy/.dsh/skills/video_music_downloader/scripts/download.py" -f "bestaudio/best" -x --audio-format flac -o "D:/Users/kangdy/Downloads/video-downloads/%(title)s.p%(playlist_index)02d.%(ext)s" "https://www.bilibili.com/video/BV1Gv4y1X7j3"
```

## YouTube 字幕获取契约

`--extractor-args "youtube:player_client=android"` 仅用于字幕枚举/获取的客户端策略，不是所有 YouTube 媒体下载的强制参数。
枚举可配 `--list-subs --skip-download`；获取可配 `--write-subs --write-auto-subs --sub-langs en --convert-subs srt --skip-download`。客户端选项不得自动扩散至普通视频/音频下载。
字幕来源筛选、滚动字幕清洗、ASR、翻译与封装编排归 bilingual-subtitle；本模块不定义其算法与参数。

## 下游输出接口

`--print` 的 stdout 可能混入 `[cookie]`、`[fast]`、`[bili-quality]` 等日志。不要取第一行当标题；按明确日志前缀过滤，并验证预期数据形状。probe 输出本身是面向人的报告，不是 JSON API。
成品规格回验**仅对 B站**，比较预期与 ffprobe 规格，并依赖产出记录钩子。未记录到产出、文件不存在、ffprobe 不可用或执行/解析失败时可能跳过；规格差异只告警，**不改变下载退出码**，不能当作“所有站点成功退出即已验收”。
`mp4a`（格式名）与 `aac`（编解码器名）表示同一音频时可能误报；应核对实际编码而不是忽略所有警告。解码校验见[下载参考](../references/download-path.md#验证方法)。

## 黑名单

[blocklist.txt](blocklist.txt) 默认可选；存在且非空时启用预检与最终条目拦截。部署必须提供时设置 `VIDEO_DOWNLOADER_REQUIRE_BLOCKLIST=1`，缺失即失败关闭。
每行可用 AV/BV 格式或站点命名空间（如 `bilibili:BV1Gv4y1X7j3`）；YouTube 为 `youtube:` 后接视频 ID，避免跨站碰撞。此处示例只说明格式，不授权将该示例加入实际黑名单。

## 只读接口检查

`download.py --help` 可打印 yt-dlp 帮助，但当前包装器会随后以 `YTDLP_ARGUMENT_PARSE_FAILED` 拒绝，不能把它当成成功的健康检查。使用本机 Python 的 `-m yt_dlp --help` 查看上游参数，并读包装器实现核对特有行为。
`cdp_cookies.py` 没有帮助分支，勿用 `--help` 做离线检查；参数见[认证文档](../references/authentication.md)。
