> DEPRECATED: 本文仅作历史探索归档，现行规则与参数以 SKILL.md 为准。

# 下载技能文档重构回执

## 1. 改动文件清单

仅在 video_music_downloader 内改动，未修改 bilingual-subtitle。

### 修改（各一行）

- SKILL.md：421 行压缩为 60 行，保留名称，增加导览/决策树/确定性 PowerShell 命令/红线/退休入口。
- DOWNLOAD-PATH.md：原地瘦身为导航指针，无平行现行版本。

### 新建（各一行）

- APPENDIX.md：拓扑、模块职责表、六条不变量。
- scripts/README.md：当前 CLI、音质、分P范围/唯一名、字幕获取、下游与黑名单契约。
- references/authentication.md：认证、真实依赖位置与 CDP 导出操作。
- references/download-path.md：当前下载通路、维护导航、台账/回退不变量、边界与验证方法。
- history/SKILL-before-refactor.md：旧稿完整保存并加墓碑。
- history/DOWNLOAD-PATH.md：旧稿完整保存并加墓碑。
- history/MIGRATION-MAP.md：在重写前产出的逐节迁移映射。
- history/README.md：历史索引。
- history/retired-2026-11-download-and-subtitle/WHY.md：退休理由和现行去向。
- history/retired-2026-11-download-and-subtitle/download_and_subtitle.py：仅复制原脚本，原件未删未改。
- history/REFACTOR-RECEIPT.md：本回执。

### 移动（原根目录 → history/backups/，各一行）

- DOWNLOAD-PATH.md.bak.20261016_225419
- DOWNLOAD-PATH.md.bak.20261016_231828
- DOWNLOAD-PATH.md.bak.20261016_234037
- DOWNLOAD-PATH.md.bak.20261016_235125
- DOWNLOAD-PATH.md.bak.20261017_000628
- DOWNLOAD-PATH.md.bak.20261017_001100
- DOWNLOAD-PATH.md.bak.20261017_001737
- SKILL.md.bak.20261016_225419
- SKILL.md.bak.20261016_231828
- SKILL.md.bak.20261016_234037
- SKILL.md.bak.20261016_235125
- SKILL.md.bak.20261017_000628
- SKILL.md.bak.20261017_001100
- SKILL.md.bak.20261017_001737

实际是两组各七份，共十四份根文档备份；备份保持字节不变，不是以 .md 结尾的现行 Markdown。scripts 内所有旧脚本备份未移动。

## 2. C05 与跨技能重复定义四处

| 项 | 本侧结果 | 边界/理由 |
|---|---|---|
| C05 退休 pget | 本侧维持 download.py 唯一入口，SKILL 明确不得绕开包装器；不恢复 pget | 陈旧指令实际在 bilingual-subtitle/WORKFLOW.md，本执行者不越界，已通知 Lead 联动修正；不宣称跨技能 C05 已全部闭环 |
| 交付音质 | 已改：从 SKILL 大段参数定义收敛到 scripts/README.md 的“音频交付契约”；考核与转码故事归历史 | 用户交付物使用最好音源；纯一次性输入可降规格；不复制 ASR 采样参数。B 应只定义本批是否交付并引用该契约 |
| 分P范围/命名 | 已改：scripts/README.md 定义默认全P、两种收窄接口、唯一名、query 与 playlist_index 禁配 | 不宣称 title 恒唯一或包装器无条件追加 pNN。B 的 --parts/缓存语义仍由 B 负责，不混成同一接口 |
| YouTube android | 已改（N02）：仅字幕枚举/获取适用，不是全部媒体下载强制参数 | 旧一键脚本的宽范围做法随原稿/副本归历史，不把它当当前策略 |
| 顺序与编排 | 已改（N03）：SKILL / APPENDIX / WHY 三处统一“已退休→history→现在用 bilingual-subtitle 技能” | 原件暂留但不再公开为支持入口；下载技能不复制 B 的三阶段调度与清理规则 |

## 3. 占位符与不确定命令替换

| 旧写法 | 当前写法/处置 |
|---|---|
| <python> / 裸 python | C:/Users/kangdy/.dsh/binaries/python/versions/3.13.12/python.exe |
| <downloader> / 裸 download.py / cwd 依赖 scripts/download.py | C:/Users/kangdy/.dsh/skills/video_music_downloader/scripts/download.py |
| <dir> / <子目录> | D:/Users/kangdy/Downloads/video-downloads/ |
| <URL> / <B站URL> | 以真实 BV1Gv4y1X7j3 URL 作可替换任务输入示例，明确并未执行 |
| <文件>.part.chunks / <ts> | 用运行时后缀和自然语言说明，不伪造现存输入 |
| %%(title)s / cmd 的 ^ 续行 | PowerShell 使用 %(title)s 和单行命令，避免不同 shell 转义混用 |
| <venv python> | 本技能原文无该占位符；没有修改另一技能。下载命令统一使用上述真实 Python |

非 history 六份 Markdown 的角括号占位符扫描为零；旧稿和备份保留原始占位符，只作历史证据。

## 4. 幽灵路径分类与处置

修正三例：

1. browser-auth/bilibili.json 原被误解为技能内路径：改为 C:/Users/kangdy/.dsh/browser-auth/bilibili.json，明确可选凭据候选；该绝对文件存在，但未读内容/未验证有效性。
2. ~/.dsh/browser-auth/youtube.json：展开为 C:/Users/kangdy/.dsh/browser-auth/youtube.json，消除相对技能 cwd 解析歧义；文件存在，未读凭据。
3. 裸 download.py / 相对 scripts/download.py：生产命令改为完整绝对路径；裸 cdp 导出文件名也改为完整输出路径，避免当前工作目录误读。

额外纠正：FFmpeg 不再写“已下载到 Temp”；程序目录使用 C:/Users/kangdy/.dsh/binaries/ffmpeg。Brave 完整路径含空格，不将 Files/... 的词法截段误报为缺失程序。旧 _audit{,2,3,4} 路径缩写整体随复盘归历史，不作为当前生产依赖。

模板/样例三例（不创建、不“修复”为文件）：

1. .part.chunks：运行时分块台账后缀，只有未完成下载才可能存在；明确为产物，不创建台账凑存在率。
2. .pNA.mp3：旧错误命名的观察样本，随原稿归 history；现行只说明 NA 风险，不声称该历史样本在盘上。
3. _t.mkv / _kzA.mkv：旧验收输出样例，归 history；不伪造媒体文件。现行 %(title)s 模板明确为运行时命名规则。

未将 183 条不存在引用当作 183 条生产缺失；不触碰另一技能的路径账本或模板。

## 5. DOWNLOAD-PATH 取舍

选择“原文件瘦身为指针”，而不是删除旧入口。理由：既有链接仍可导航，当前内容按职责落 APPENDIX / scripts README / references，完整旧稿含实验/复盘保存在 history/DOWNLOAD-PATH.md 并加墓碑，避免混装与第二份现行权威。逐节映射见 MIGRATION-MAP.md。

## 6. 自检证据

- read 工具返回 SKILL.md 总行数 60；程序检查 LF 无 CR；日期、轮次、考核、实测记录、复盘标记匹配为 null。
- 当前六份 Markdown：SKILL、APPENDIX、DOWNLOAD-PATH、scripts/README、references/authentication、references/download-path。
- 51 个相对 Markdown 文件引用检查：missingLinks=[]；检查以每个文档实际目录为基准，不靠上下文猜路径。检查文件存在性，不声称验证 Markdown 渲染器锚点行为。
- 现行角括号占位符：placeholderMatches=[]。
- 退休副本和 scripts/download_and_subtitle.py 的 Buffer 比较：true；原件未改未删。
- 所有已归档 .md 的墓碑都在首行；本回执同样首行墓碑。

墓碑命令（PowerShell，用 Select-String 而非 Get-Content）：

```powershell
Get-ChildItem -LiteralPath 'C:\Users\kangdy\.dsh\skills\video_music_downloader\history' -Recurse -Filter '*.md' | ForEach-Object { $m = Select-String -LiteralPath $_.FullName -Pattern 'DEPRECATED:' | Where-Object LineNumber -LE 5; '{0}: {1}' -f $_.Name, ($m.LineNumber -join ',') }
```

本回执写入后复查的实际输出：

```text
DOWNLOAD-PATH.md: 1
MIGRATION-MAP.md: 1
README.md: 1
REFACTOR-RECEIPT.md: 1
SKILL-before-refactor.md: 1
WHY.md: 1
```

另检查当前文档 19 个标题锚点：missing=[]。此为 Markdown 标题静态匹配，不代表已测试各渲染器。

保护文件 SHA256（改前=改后）：

```text
download.py   73A7A47692C7B20860534D2F5AA0E586684E5295A0F63F82183021C392D82C35
cdp_cookies.py 42AC480C3A1DFD61BCC429D26FB1D775BCA9B27315C7F7E53A83A8E59027ABBC
blocklist.txt 43CBE58ED291AE2711B2C8D9BFD7724AF19FE15E4DE674859EBB5665EE6CAB1C
```

关键事实源码证据（本次读取）：

- run_probe：download.py 2096–2186；报告条目与时长，完整元数据、不下媒体，标题截断；其参数识别局限如实记录。
- playlist：extract_context_args 901–923 显式收三种参数；run_yt_dlp_api 2047–2059 最终解析只排除 batch-file。
- MKV：download.py 2301–2305 对非 audio_only 且未指定容器时注入 mkv。
- query 与 playlist_index 禁配：沿用审计中已有实测证据，未重新联网复测；文档准确保留该限制。
- 台账：parallel_http_fd.py 302–365 创建临时名加 .chunks、预分配不作完成证明、先 _fetch 落盘后 ledger.mark；391–433 检查缺块和长度、rename 后清台账。
- 逃生门：parallel_http_fd.install 的关闭分支撤映射，默认开启；只作逃生门，不是价值素材必选。
- yt-dlp 上游 --help：退出码 0，输出可见 playlist-items、merge-output-format、write-subs、extractor-args。

## 7. 没做到/未验证

- 未运行下载、ASR、媒体解码、真实站点 probe、Cookie 登录验证或本地 Range 回归；本轮只做静态核对/帮助级检查，不能声称实际下载结果已通过。
- 包装器 download.py --help 打印帮助但随后报 [BLOCKED] Refusing unauditable input: YTDLP_ARGUMENT_PARSE_FAILED；不能列为成功检查，已记录当前文档，未修代码。
- cdp_cookies.py --help 没有真正帮助分支，曾意外尝试 localhost CDP 并报 WinError 10061；没有连接成功、没有导出 Cookie、没有下载，未重试。改为读取脚本核对 --output/--domain。
- 没有改另一技能，因此 C05 另一侧以及 B 对四处唯一定义的引用是否已收敛，由 Lead 联动验收。
- 未删除退休原件，按任务约定留给 Lead 在基线考核结束后处理。
- 未检验凭据有效性；认证 JSON 文件存在不等于登录有效。
- 未执行 skill-creator 的联网评测/ASR评测与查看器流程：本任务明确禁止相关长任务，且基线考核正在外部进行。
