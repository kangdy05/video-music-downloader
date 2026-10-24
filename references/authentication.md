# 认证与依赖

只维护当前认证流程；不保存 Cookie 内容或某次有效性结论。调用参数的唯一说明见 [scripts/README](../scripts/README.md)。

## 当前依赖与位置

- Python：C:/Users/kangdy/.dsh/binaries/python/versions/3.13.12/python.exe。
- yt-dlp 由此 Python 环境管理；Node.js 用于 JS 挑战求解，包装器自动探测并注入 JS runtime / EJS 组件参数。
- FFmpeg / ffprobe：C:/Users/kangdy/.dsh/binaries/ffmpeg；包装器在目录存在且调用方未指定时自动注入该位置。不是依赖 Temp 下的临时安装。
- CDP 导出脚本：[scripts/cdp_cookies.py](../scripts/cdp_cookies.py)。它没有帮助分支，传 --help 仍会连接浏览器。

## YouTube

公开视频默认不带 Cookie，先使用 JS challenge / EJS。不要维护共享或长期 Cookie 文件。
下载阶段只有在下载失败且识别为认证失败（如登录确认、Cookie 失效或 HTTP 403），并且请求是单个可解析 ID 的具体 YouTube 视频、非批次、URL 查询串不含 `list=` 时，才尝试认证恢复；取得凭据后自动重试一次。带 `-a` / `--batch-file`（含等号写法）的请求，即使只有一个 URL，也被拒绝自动重放；这不等于禁止批次下载本身。
恢复先尝试当前登录 Chrome CDP；导出失败或 Cookie 文件校验不通过时，再检查 C:/Users/kangdy/.dsh/browser-auth/youtube.json。取得的凭据使用进程私有 Netscape 临时文件，退出时尝试清理。
另有独立的黑名单预检阶段恢复：启用有效黑名单时，YouTube 候选的条目检查返回 `AUTH_ERROR`，会尝试刷新凭据一次并重检该候选；通过后将凭据用于后续流程。它不套用上述下载重放的单视频条件，不能与“下载失败后重试”混为一谈。
该 JSON 是可选凭据候选，不保证存在或登录有效；安装位置推导及兜底查找由 download.py 的 browser-auth resolver 决定。
字幕客户端策略只引用[字幕获取契约](../scripts/README.md#youtube-字幕获取契约)，不要应用到全部媒体路径。

## Bilibili

下载路径按调用方指定 Cookie、技能内 [scripts/cookies_bilibili.txt](../scripts/cookies_bilibili.txt)、C:/Users/kangdy/.dsh/browser-auth/bilibili.json 的顺序检查候选。JSON 是 Playwright 登录态候选，不是技能内 browser-auth 子目录。
首个登录预检为 `VALID` 的来源立即采用，不再检查后续来源；全部无 `VALID` 时，退回首个存在且已进入预检的来源，其状态可能是 `INVALID` 或 `UNKNOWN`，不是“取第一个可用 Cookie”。不存在的候选被跳过；JSON 转换、暂存或安全副本创建失败的候选也跳过，不参与这个回退。
包装器做结构校验和登录预检，将选定来源转换/复制到权限安全的临时路径；没有可采用候选时不带 Cookie 下载，任务结束尝试清理临时凭据。
缺少有效 SESSDATA 或登录失效时，高级画质/音频可能不可用；警告不等于必然阻止下载。网络不确定态不能直接当作 Cookie 失效。检查日志和成品规格，不以“下载成功”证明会员能力。
probe 的 Cookie 路径与正式下载不同，见[探测接口](../scripts/README.md#探测与范围)。

## 需要手动导出时

先确认已登录浏览器可用；不要未经许可强制结束用户浏览器进程。
Brave 程序位置为 C:/Program Files/BraveSoftware/Brave-Browser/Application/brave.exe；在获得许可且相关实例关闭后，以独立参数启动现有用户配置：

```powershell
& "C:/Program Files/BraveSoftware/Brave-Browser/Application/brave.exe" --remote-debugging-port=9222 --user-data-dir="C:/Users/kangdy/AppData/Local/BraveSoftware/Brave-Browser/User Data" --no-first-run
& "C:/Users/kangdy/.dsh/binaries/python/versions/3.13.12/python.exe" "C:/Users/kangdy/.dsh/skills/video_music_downloader/scripts/cdp_cookies.py" --output "C:/Users/kangdy/.dsh/skills/video_music_downloader/scripts/cookies_bilibili.txt" --domain bilibili.com
```

上面是有副作用的认证操作，不是只读自检。导出器 --output 接受绝对路径，若传相对路径则以技能 scripts 目录为基准；--domain 过滤域名，不给则导出全部域，不推荐省略。
