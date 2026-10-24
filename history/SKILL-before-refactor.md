> DEPRECATED: 本文仅作历史探索归档，现行规则与参数以 SKILL.md 为准。

---
name: video-music-downloader
description: "当需要下载 YouTube 或 Bilibili 视频、提取 MP3 音频、获取 B站 Hi-Res 无损音频时使用。支持 Chrome/Brave CDP 提取 Cookie、YouTube JS 挑战自动求解(ejs),输出到 D:/Users/kangdy/Downloads/video-downloads/,下载前自动检查 blocklist 拦截。"
---

# Video / Music Downloader

全能下载器，支持 **YouTube** 和 **Bilibili**，可下载视频或仅提取音频 MP3。

## 输出目录

`D:\Users\kangdy\Downloads\video-downloads\`

## Cookie 管理

- **YouTube 默认不使用 Cookie**：公开视频首先走 JS challenge / EJS；不维护共享或长期保存的 `cookies_youtube.txt`。
- 若 YouTube 返回 `Sign in to confirm`、Cookie 无效或 HTTP 403，`download.py` 会自动触发**凭据恢复链**：
  1. 首先尝试连接当前已登录的 Chrome CDP 会话（端口 9222）；
  2. 若 CDP 不可达或端口未开放，自动降级检查本地 `~/.dsh/browser-auth/youtube.json`（Playwright 登录凭据），动态转换为进程私有的 Netscape Cookie 临时文件；
  3. 仅对当前 URL 重试一次，无论任务成功或失败，退出时均自动清理临时凭据，不残留明文。
- Bilibili 大会员使用 `scripts/cookies_bilibili.txt` 或 `browser-auth/bilibili.json`；包装器会复制到安全临时路径供本次 yt-dlp 使用，随后清理。
- **自动 JS 挑战求解**：`download.py` 会自动检测系统中的 Node.js 运行时并注入 `--js-runtimes node` 与 `--remote-components ejs:github`，无需手动指定。

### ⚠️ 每次下载都看这一行：B 站 Cookie 是否还有效

2026-11 考核实测输出：

```
[WARN] Cookie 来源无效: 技能目录 scripts/cookies_bilibili.txt
       - 本地结构校验失败: 缺少关键登录字段 SESSDATA（SESSDATA 存在但已过期）
```

**这条警告意味着本次只能拿免费档画质**：4K / Hi-Res / 杜比全景声全都选不到。
包装器**不会静默降级**（这是对的），但它也不挡下载——**光看「下载成功」是发现不了的**。

**恢复办法**：按下面「CDP Cookie 提取 / Bilibili（Brave）」重新导出到
`scripts/cookies_bilibili.txt`（文件里必须有有效的 `SESSDATA`），
或改用 `~/.dsh/browser-auth/bilibili.json`。

## 音源质量：交付物用最好音源，**只有一次性输入才可降规格**

2026-11 考核明确的一条（先前被写反过）：

| 这条音频是… | 该用什么 |
|---|---|
| **交付物**（用户要的 mp3 / flac） | **必须用最好音源**：`-f "bestaudio/best"`，B 站让它自动挑 Hi-Res FLAC / 杜比全景声。**绝不为省流量降规格。** |
| **一次性输入**（只为喂 ASR、用完即弃） | 才可以降规格（如 `-ar 16000 -ac 1`）—— Whisper 反正只吃 16 kHz 单声道 |

**不要把两者混为一谈。** 曾有过一条「音频也用受限规格」的建议，那是**错的**：
用户要的 mp3 是**交付物**，降规格＝交付次品。
而且本技能最慢的一步是 ASR，省音频下载量对总时长几乎没有帮助，却牺牲交付质量。

### 重编码是真实的质量事件，不是「误报」

`-x --audio-format mp3` 会把 B 站的 aac 源做**有损→有损重编码**
（实测交付 mp3 226 kbps ← 源 aac ~192 kbps）。成品回验会报出来：

```
[WARN] 成品规格低于预期，差异: 音频编码 mp4a -> mp3
```

**用户明确要 mp3 时这是预期内的**，但它**描述的是真实发生的转码**，不是审计出错。

> 对照：视频 MKV 上的 `mp4a -> aac` 才是**真误报**——同一个流，
> `mp4a` 是 yt-dlp 的**格式名**、`aac` 是 ffprobe 的**编解码器名**。
> 两者长得像，含义完全不同。

## 使用方式

### 下载视频（默认最高音画质 + MKV 封装）

用户偏好已锁定：**视频封装统一默认采用 `.mkv` 容器**（原生完美承载 Hi-Res FLAC、杜比全景声 Atmos、4K/8K HDR 与杜比视界，绝不压缩重编码音轨）。

```bash
# 视频（推荐：包装器默认 MKV；B 站自动临时 Cookie、最高可用音画质）
"C:/Users/kangdy/.dsh/binaries/python/versions/3.13.12/python.exe" ^
  "C:/Users/kangdy/.dsh/skills/video_music_downloader/scripts/download.py" ^
  -o "D:/Users/kangdy/Downloads/video-downloads/%%(title)s.%%(ext)s" ^
  "<URL>"

# MP3（YouTube 默认不带 Cookie；B 站同样由包装器安全注入 Cookie）
"C:/Users/kangdy/.dsh/binaries/python/versions/3.13.12/python.exe" ^
  "C:/Users/kangdy/.dsh/skills/video_music_downloader/scripts/download.py" ^
  -f "bestaudio/best" -x --audio-format mp3 --audio-quality 0 ^
  -o "D:/Users/kangdy/Downloads/video-downloads/%%(title)s.%%(ext)s" ^
  "<URL>"
```

### 下载 Hi-Res 音频（Bilibili）

`download.py` 自动检测 B站 Hi-Res / Atmos 音频；先选 Atmos (`30250`)，其次选 FLAC (`30251`)，再回退最高可用音频。

```bash
"C:/Users/kangdy/.dsh/binaries/python/versions/3.13.12/python.exe" ^
  "C:/Users/kangdy/.dsh/skills/video_music_downloader/scripts/download.py" ^
  -f "bestaudio/best" -x --audio-format flac ^
  -o "D:/Users/kangdy/Downloads/video-downloads/%%(title)s.%%(ext)s" ^
  "<B站URL>"
```

检测逻辑：
- 通过 `yt-dlp -j` 获取实际可用格式；
- Atmos 优先于 Hi-Res FLAC，之后按可用音频码率回退；
- 单视频下载会按视频与音频分别评分；批量/多 P 则保留 yt-dlp 动态选流，避免跨条目 format ID 错配。
- 未检测到时回退到原始 `bestaudio`

### B 站最高音画质组合

优先使用 `download.py`，不要把技能目录内的 Cookie 文件直接传给裸 `yt-dlp`：包装器会创建权限安全的临时副本，并在结束后清理。

```bash
"C:/Users/kangdy/.dsh/binaries/python/versions/3.13.12/python.exe" ^
  "C:/Users/kangdy/.dsh/skills/video_music_downloader/scripts/download.py" ^
  -o "D:/Users/kangdy/Downloads/video-downloads/%%(title)s.%%(ext)s" ^
  "<B站URL>"
```

选择优先级（仅在视频实际提供且账号权限允许时）：

1. 视频：8K (`30127`) → 杜比视界 (`30126`) → HDR (`30125`) → 4K SDR (`30120`) → 高码率 1080P (`30112` / `100143`)；
2. 音频：杜比全景声 (`30250`) → Hi-Res FLAC (`30251`) → 最高可用音频；
3. 视频默认封装：**MKV**。包装器使用 FFmpeg 流复制，不重新编码音视频。

高级格式通常需要大会员 Cookie，且并非每个视频都提供。批量或多 P 下载不会复用首条视频的 format ID，以避免跨条目格式错配；会保留 yt-dlp 的动态选择。

## CDP Cookie 提取

### YouTube（Chrome / 本地凭据回退）

通常无需手动导出 Cookie。`download.py` 只会在单个 YouTube URL 出现 `Sign in to confirm`、Cookie 无效或 HTTP 403 时，自动执行认证恢复：

1. 优先尝试连接当前 Chrome CDP 会话（端口 9222）；
2. 若 CDP 无法连接，自动从 `~/.dsh/browser-auth/youtube.json` 中转换恢复有效的进程私有 Netscape Cookie 临时文件；
3. 校验该文件确实包含 YouTube 登录 Cookie 后，仅对当前 URL 重试一次；
4. 无论成功或失败，任务结束都会自动删除该临时文件，绝不共享或残留。

### Bilibili（Brave）
1. 关闭所有 Brave，用调试模式启动：
```
taskkill /im brave.exe /f
"C:/Program Files/BraveSoftware/Brave-Browser/Application/brave.exe" --remote-debugging-port=9222 --user-data-dir="C:/Users/kangdy/AppData/Local/BraveSoftware/Brave-Browser/User Data" --no-first-run
```
2. 运行：
```
"C:/Users/kangdy/.dsh/binaries/python/versions/3.13.12/python.exe" "C:/Users/kangdy/.dsh/skills/video_music_downloader/scripts/cdp_cookies.py" --output "cookies_bilibili.txt" --domain bilibili.com
```

## 前置条件

- yt-dlp（已安装，pip 管理）
- Node.js（用于 YouTube JS 挑战求解）
- ffmpeg（用于转 MP3，已下载到 Temp）

## 探测模式 `--probe`（不下载，只报分P）

**拿到链接先跑这个。** 专治"多P视频被当成单P"：

```powershell
& "C:/Users/kangdy/.dsh/binaries/python/versions/3.13.12/python.exe" `
    scripts/download.py --probe "<URL>"
```

输出：

```
[probe] https://www.bilibili.com/video/BV1Gv4y1X7j3
  分P数  : 2
    p01  【蓝光原盘】…慕尼黑现场 2022 p01 …   67.0 分
    p02  【蓝光原盘】…慕尼黑现场 2022 p02 2    72.7 分
  总时长 : 139.7 分 (2.33 小时)
  [!] 多分P：每个分P是【独立视频】——要分别跑流程，
      输出文件名与缓存键都必须带 pNN，否则互相覆盖/串味。
```

**为什么需要它**：`yt-dlp -j` 对多P视频输出**多行 JSON，一分P一行**；
只取"第一条"是很自然的写法，而它只看得见 p01。
实测代价：把 139.7 分钟的视频当成 67.0 分钟，并漏掉另一个分P的全部工作。

> 内部自检（preflight）一直用 `--flat-playlist -j` 枚举，但**没有对外口**，
> 于是每个调用方都临时写一个、各自踩同一个坑。现在它是正式接口。

**实现要点**（改 `run_probe()` 时注意）：

* **不要加 `--flat-playlist`** —— 它省掉每条完整元数据，结果是 title/duration 全空，
  只能数出分P数、说不出各P多长。实测：带它 → 2 条但 duration 缺失；不带 → 2 条且有 4023s / 4361s。
* 复用 `get_safe_cookie_copy()` 的临时副本机制，**不直接读原始凭据文件**，用完即删。
* **标题是截尾显示的**（`run_probe` 里 `str(title)[:54]`）。2026-11 考核实测：
  BV1cf4y1h7GR 的 12 个分P 标题共享一段长前缀，截尾后**12 行看起来一模一样**，
  区分信息（`…已分P pNN 几.片段名`）全在被截掉的尾部。
  **看探测输出时别以为它们同名**——要确认就得看完整标题。

## 给下游调用方的接口约定

本技能是**被调用的**（字幕流水线、一键脚本都会调它），所以这几条对外事实要写清：

1. **`--print` / `--probe` 的 stdout 里混着日志行**：`[cookie]`、`[fast]`、`[bili-quality]`
   等都走 stdout，**不是 stderr**。调用方解析时**不要取第一行**——
   2026-11 实测：取 `lines[0]` 拿到的是
   `[cookie] 提示：检测到 …cookies_youtube.txt…`，于是「标题」变成一整条日志。
   **日志行都带 `[` 前缀，滤掉后剩下的才是真数据。**
2. **下游会逐分P 调用**：多分P 场景下游按 `?p=N` 逐个调，产物是每个分P 一组
   `<title>.mp3` / `<title>.mkv`。**下游不依赖跨分P 的任何共享状态。**
3. **产物可能被下游清理**：`<title>.mkv`（无字幕视频）在字幕流水线里是**中间产物**，
   默认会被删；`<title>.mp3` 与 `<title>.bilingual.mkv` 是**成品**，不会被删。
   本技能的职责到「把文件下下来」为止，**清理归下游**。
4. **本技能不做编排**：不要在这里加「下载 + 转写 + 封装」的循环。
   编排归 `bilingual-subtitle`（它有单进程的模型复用与阶段报告）；
   在这里再实现一遍只会多一处要同步的真相。

## 多分P视频：先探测，再决定范围

**默认行为是「全分P」。** 不带 `?p=` 的链接会把**所有分P 都下一遍** —— 这是刻意的：
技能明确「每个分P是独立视频」，只做一个是**静默交付缺一半**（不报错），
而用户给的是一个链接。**收窄必须显式做**（`?p=N`）。

**拿到任何链接，先跑 `--probe`。** 分P 是三个都不报错的坑（同 `bilingual-subtitle` 的「先数分P」）：
当成一个视频跑 → 交付缺一半；输出名不带 pNN → 互相覆盖；缓存键相同 → 串味。

### 只想下一个分P：用 `?p=N`

2026-11 考核实测（BV1cf4y1h7GR，**12 个分P / 总时长 65.3 分**）：

```
--probe "…/BV1cf4y1h7GR"      →  分P数 12
--probe "…/BV1cf4y1h7GR?p=1"  →  分P数  1     ← 收成单P，下载范围随之收窄
```

`?p=N` 是链接层面的收窄入口；另有 `--playlist-items` 走 yt-dlp 的条目选择（见下）。

### `--playlist-items` / `--playlist-start` / `--playlist-end` **是生效的**

> **2026-11 纠正**：本节原先写「白名单故意排除、传了没用」——**那是错的**。
> 我把 `download.py:327-344` 的 `audit_context_args`（**审计上下文**，它确实不收 playlist 限制，
> 以免漏审）当成了最终转发白名单。真正的转发在 `extract_context_args`（`:901-905`），
> 里面**显式包含**这三个参数；最终 API（`:2047-2059`）只额外排除 `--batch-file`。

**实测（`--skip-download --print "%(title)s"`）：**

| 命令 | 输出条数 |
|---|---|
| 不带 playlist 参数 | **12** |
| `--playlist-items 3` | **1**（p03） |
| `--playlist-items 9-11` | **3** |

**所以 `?p=N` 不是唯一入口**，多分P 收窄有两条路：

* `?p=N` —— 单分P，链接层面；
* `--playlist-items N` / `9-11` —— 交给 yt-dlp 的条目选择，**下载与选流都接受它**。

> 设计意图（读源码得出）：**预检（preflight）不使用用户的 playlist 限制**，免得漏审条目；
> **最终下载与选流接受限制参数**。两者不是一回事。

### 多分P 的产物命名要带 pNN

默认模板 `%(title)s.%(ext)s` 在 B 站通常够用（每个分P 的 title 自带 `pNN`），
但**标题相同的稿件会静默覆盖**。要保险就显式写：

```powershell
-o "D:/Users/kangdy/Downloads/video-downloads/%(title)s.p%(playlist_index)02d.%(ext)s"
```

> ⚠️ **这个模板与 `?p=N` 不能同时用。** 配 `?p=N` 时 yt-dlp 把它当**单视频**，
> `playlist_index` 不存在 → 渲染成字面量 **`NA`**（实测产物名 `…1.极品料理.pNA.mp3`）。
> **单P 场景直接用 `%(title)s.%(ext)s`**；要多分P 又各自带 pNN，就别带 `?p=`、整体下载。

### `download_and_subtitle.py` **不处理分P**（已知缺口，未修）

它用固定临时名 `_audio` / `_video` / `_subtitle`，且 `fetch_title` 只取 `--print` 的**第一行**。
对 12 分P 的片子：12 个分P 写进**同一路径互相覆盖**，然后 `listdir` 挑一个去转写，
**其余静默丢弃**。
→ **多分P 视频不要用这个一键脚本**；用 `download.py` 逐个下 `?p=N`。

## 边下边做字幕（一键脚本）

`scripts/download_and_subtitle.py`：优先抓取官方人工字幕（YouTube 强制走 `player_client=android` 客户端避免被隐匿），若无可用字幕则后台启动 Whisper 转写，同时并行下载原画视频并封装。

## Blocklist 黑名单

`scripts/blocklist.txt` — 默认可选；文件存在且非空时，`download.py` 会启用严格预检与最终条目拦截。每行可写兼容格式 `AV...` / `BV...`，或推荐的命名空间格式 `bilibili:BV...`、`bilibili:av...`、`youtube:<id>` 以避免跨站 ID 碰撞。若部署要求该文件必须存在，可设置环境变量 `VIDEO_DOWNLOADER_REQUIRE_BLOCKLIST=1`，缺失时即 fail-closed。

```bash
# 手动追加禁止项
echo "AV116588816631835" >> "C:\Users\kangdy\.dsh\skills\video_music_downloader\scripts\blocklist.txt"
```

## 注意

- YouTube 需要 EJS 远程组件解决 n-challenge
- Bilibili 需要大会员 Cookie 获取高码率
- **B站 Hi-Res 音频**：使用 `download.py` 包装器自动检测 FLAC/96kHz/24bit/杜比全景声
- **Blocklist**：`scripts/blocklist.txt` 中的 AV/BV 号会被 `download.py` 自动拦截
- **ffmpeg/ffprobe**：`C:\Users\kangdy\.dsh\binaries\ffmpeg\`（已安装）
  - 使用 `--ffmpeg-location` 参数指定路径，自动完成格式转换
  - 转换后的音频格式可用：`mp3`（有损）、`flac`（无损）、`m4a`、`opus`、`wav` 等
- **mutagen**：已安装（用于嵌入元数据和封面）
- **多连接下载的中间态**：`<文件>.part.chunks` 是**分块台账**（成功即删）。
  它还留在盘上说明上一次没跑完，下次会按台账续传。
  **不要**把「`.part` 长度等于总长」当成下完了——这正是 2026-11 那次
  「能播但 445 行解码错误」的成因（详见 `DOWNLOAD-PATH.md` §五·1）。
  另一半：`.part.stale-<ts>` 是**安全挪开**的成品名旧文件（`--no-part` 时回退前保底），
  不是垃圾文件，确认没用再删（**会随失败次数累积**，出现第 2 份时日志会印份数与占用，
  但本下载器不替你删——那些字节可能正是你想改名回去续传的半成品）；
  **回退前任何残骸都会被挪出目标路径**——因为 yt-dlp 自己的重试也会按文件长度续传
  （详见下），`continuedl=False` 只挡第一个连接。

## 考核实测记录（2026-11，BV1cf4y1h7GR，12 分P / 65.3 分）

| 宣称 | 实测 | 结论 |
|---|---|---|
| `--probe` 报分P数与每P时长 | 分P数 12、逐P时长、总时长 65.3 分 | ✅ |
| 视频默认封装 **MKV** | 不给 `-f` 时 `[Merger] Merging formats into "…_kzA.mkv"` | ✅ 成立 |
| `[fast]` 自报路数与速率 | `已启用多连接下载：8 路 x ≤64 MB（块大小按文件自适应）` + 逐文件 `MB / s = Mbit/s`（**MB = 本次取回字节，不是文件总长**） | ✅ **2026-11-16 修复后复核**：行形状不变，荒谬速率已消除 |
| 逃生门 `DSH_PARALLEL_HTTP=0` | `多连接下载已关闭（DSH_PARALLEL_HTTP=0），使用原生下载器` | ✅ |
| Blocklist 生效 | `scripts/blocklist.txt` 存在（69 B / 一条 AV 号），**本片未被拦** | ⚠️ **只验证了「文件存在且在加载时不崩」**；**没有验证命中拦截**（本片不在名单里）。审核指出：要证明拦截真的生效，得拿一个**名单内的 ID 实跑一次** |
| 画质审计不静默降级 | 印 `[WARN] Cookie 来源无效…`；**没有**偷偷降级 | ✅ |
| 成品回验 | `[WARN] 成品规格低于预期，差异: 音频编码 mp4a -> aac` | ⚠️ **真误报**（见下） |

**🔴 2026-11 第三轮考核又抓到并修掉一个硬崩溃**：`-x --audio-format mp3` 这条**文档化的
MP3 流程**，在**中文文件名**下走到最后一步崩：

```
File "download.py", line 1717, in probe_media_specs
    payload = json.loads(result.stdout)
TypeError: the JSON object must be str, bytes or bytearray, not NoneType
```

根因**不是捕获、是编码**：`subprocess.run(..., text=True)` **没给 `encoding`**，
于是用本机 locale（GBK）解子进程输出；ffprobe 的 JSON 里带着**中文文件名**（UTF-8），
GBK 解不开 → **读取线程抛 UnicodeDecodeError 而死** → `result.stdout` 停在 `None`
→ **产物已生成、退出码却是 1**。

**为什么此前没暴露**：先前测试用了 ASCII 路径（`%TEMP%\_kzA.mkv`）。
而本技能**默认模板就是 `%(title)s.%(ext)s`** —— 中文标题会把非 ASCII 字节带进 ffprobe 输出，
**只要该字节在 locale 下解不开就会崩**。
> **范围限定（2026-11 审核）**：能不能崩**取决于 locale、具体 UTF-8 字节与 ffprobe 输出**，
> 不能由一例概括成「任何中文文件名必崩」。
> 准确表述：**在 GBK locale + 该中文文件名下实测复现过一次**；现已固定 `encoding="utf-8"`。

已修：`download.py` 里 5 处 `text=True` 本只有 2 处带 `encoding`，**另 3 处已补**
（`:935`、`:1707`、`:1961`），改后同一趟下载 **exit=0**。

**⚠️ `%(playlist_index)02d` 与 `?p=N` 不能同时用**：配 `?p=N` 时 yt-dlp 视为单视频，
该字段不存在 → 产物名出现字面量 **`NA`**（实测 `…1.极品料理.pNA.mp3`）。见「多分P」一节。

**⚠️ 误报一条**：`mp4a` 是 yt-dlp 的**格式名**、`aac` 是 ffprobe 的**编解码器名**，
指的是同一个东西。**只要存在音频审计、且预期格式名与成品编解码器名不同，就会触发**
（如 `mp4a.*` 对 `aac`）——源码 `download.py:1837-1844` 在 `want_acodec` 存在且与实测不等时
才计入 `drops`，`want` 还会 `split('.')[0]`。**不能说「每次下载都会响」**（FLAC/Opus 等目标
不一定命中）。未修。

**只选单路流的 `-f` 会绕开 MKV 合并**：`-f 30064` 只选视频、没有可合并的音轨 → 产物是 `.mp4`。
> **别一概而论**：`-f bestvideo+bestaudio` 这类**多路**选择仍会正常合并成 MKV。
> 另外 `DOWNLOAD-PATH.md` §七 的第一个验收命令**已经删掉 `-f`**（并要求看到 `[Merger] … .mkv`），
> 只有第二条「关闭多连接」的命令仍用 `-f 30064`。**§七 不再「测不出 MKV 承诺」。**

### 🔧 多连接下载器：2026-11-16 已修（别再照旧说"有问题"）

现象（考核实测 `BV1cf4y1h7GR?p=10`）：

```
[fast] 多连接下载 8 路 x 64 MB  |  68.2 MB / 0.0s = 95309830.4 Mbit/s
成品能播，但 ffmpeg 报 445 行 Invalid NAL unit size / missing picture in access unit
```

**根因（有源码级证据，不是猜）**：完成判定**只看 `.part` 文件长度**，而下载器开局
`f.truncate(total)` 会把 `.part` 预撑成满长度（未写区域是洞）⇒ 任何一次中断（驱动超时杀进程、
某块失败）都留下满长度残骸，下一轮**一块不取**就 rename 成品并返回 True。
`0.0s` 有两个可能来源（跳过下载 / 回环上极快完成），**生产那次是前者**——只有它与
「产物是空洞」同时成立。另一半洞：**旧版中断留下的满长度残骸 + 之后走原生**
（探测失败，或按当时的建议设 `DSH_PARALLEL_HTTP=0`）会被原生按 `.part` 长度续传
判成"已下完"（`http.py:59-64`、416 分支 `:149-182`）。

**已修**（第一轮 + 同日三轮独立审核后的第四轮）：① 新增分块台账 `<文件>.part.chunks`，
每块**数据 fsync 之后才登记**、台账**先写盘再改内存**；启动只认台账，长度只用来补齐文件，
表头不匹配或**文件比台账小**就整份重下；② 完成前校验块集合与长度，不过就**清理半成品**；
③ 回退原生时**清场 + `continuedl=False`**：删掉 `.chunks`；`--no-part` 时成品名上已有文件 ⇒
挪到**唯一**的 `.stale-<ts>`；**目标路径上不留任何文件**——因为 yt-dlp 自己的重试也会
按文件长度续传（`http.py:237-246` → `:79-86`），`continuedl=False` 只挡第一个连接；
清场失败⇒直接失败；
④ `Content-Range` 缺头即失败；⑤ 速率行**墙钟 < 0.2 s 不报速率**、台账命中时印「跳过」；
⑥ 块大小自适应；⑦ 先 `rename` 再发 `finished`、回退实例继承 progress hook；
⑧ **`-` / 非字符串 filename 交回原生**（否则数据会写进名为 `-` 的文件、stdout 0 字节）；
⑨ 逃生门关闭时**真撤掉协议表映射**；⑩ **删掉超长残骸后必须重建目标文件**；
⑪ 文件准备（整段）/结尾检查的 `OSError` 一律转成干净回退（外部占用、同名并发）；
⑫ 回归脚本自己钉 UTF-8，不靠 `PYTHONIOENCODING`。

**证据**：`scripts/tests/parallel_http_fd_regress.py`（本地 Range 服务器，**91/91 通过**，
不设 `PYTHONIOENCODING`、GBK 控制台 + 重定向也照跑）。
包含 **T0/T0b 两条事故复现**（预置残骸 + 真杀进程的中断全过程）、T13–T21（第一轮审核反例）、
T18b/T22–T24（第二轮：`-` 真走 stdout、超长残骸删后重建、`nopart` 空洞成品要挪走、同名并发不抛异常）、
T25/T26（第三轮：短而带洞的残骸不许被当成有效前缀、残骸被句柄占住时自己的 `OSError` 不许逃逸）、
**T27a/T27b（第四轮：yt-dlp 自己的重试按残骸长度续传——T27a 证明我们挡住了，
T27b 是负对照，证明那条路径真的存在）**。

> 四轮独立审核都判**不通过**，各自逼出一批修复（7 条 → 3+1 → 3 → 1 个 S1）。
> **证据链**都在 `D:\dsh\video-dl-parallel-fix\_audit{,2,3,4}\`。
> 教训两句：①**"我自己的回归全绿"从来不是验收**——四轮全是审出来的，其中两次是"修复引入的新问题"；
> ②**"加了一层防护"不等于"路径被堵死"**——最后一条（S1）是"原生自己的重试也会续传"，
> 只有"目标路径上没有文件"这种结构性事实才真堵得住。
> 结论仍然成立的只有一句：**看到一个不可能的数字（例如 0.0s 的万兆速率）就当红灯。**

⇒ **高价值素材不再需要 `DSH_PARALLEL_HTTP=0`**；逃生门仍保留（关掉时真撤映射）。
⇒ **看到荒谬速率仍然当红灯**——它曾经是这次事故唯一的外部症状。

### 常用下载命令示例

```bash
# YouTube 视频（默认无 Cookie；最高可用画质，默认 MKV）
python download.py -f "bestvideo+bestaudio/best" <URL>

# YouTube 视频 + 完整提取英文字幕（核心：加 android 客户端参数防漏官方人工字幕，默认 MKV）
python download.py --extractor-args "youtube:player_client=android" --write-subs --write-auto-subs --sub-lang en --convert-subs srt -o "D:/dsh/video-downloads/<子目录>/%(title)s.%(ext)s" <URL>

# YouTube MP3 / FLAC
python download.py -f "bestaudio/best" -x --audio-format mp3 --audio-quality 0 <URL>
python download.py -f "bestaudio/best" -x --audio-format flac <URL>

# Bilibili 视频 / FLAC：包装器自动使用一次性 Cookie 副本并选择可用高级流
python download.py <B站URL>
python download.py -f "bestaudio/best" -x --audio-format flac <B站URL>
```
