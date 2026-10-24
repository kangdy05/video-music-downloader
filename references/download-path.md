# 当前下载通路与安全语义

## 目录

- [通路与改动导航](#通路与改动导航)
- [多连接实现](#多连接实现)
- [台账与回退不变量](#台账与回退不变量)
- [运行边界](#运行边界)
- [验证方法](#验证方法)

CLI、音源、分P和命名只在 [scripts/README](../scripts/README.md) 定义；认证只在[认证参考](authentication.md)定义。这里不维护第二套调用规则或参数默认值。

## 通路与改动导航

[download.py](../scripts/download.py) 执行参数解析与可审计 URL 提取 → 凭据解析与隔离 → 条目预检/黑名单 → B站选流与画质审计 → yt-dlp 下载 → 仅 B站尝试 ffprobe 成品规格回验。
回验依赖产出记录钩子；未记录到产出、文件不存在、ffprobe 不可用或执行/解析失败时可能跳过。规格差异只告警，不改变下载退出码；不能据此认为所有站点成功退出即已验收。
审计和选流仅传递所需上下文参数；最终 yt-dlp API 会解析调用参数，单独排除已快照处理的 batch-file，不能概括为“最终仅转发白名单”。

| 维护对象 | 所有者 |
|---|---|
| Cookie 来源/校验 | download.py：resolve_bilibili_cookie_source、refresh_youtube_cookies |
| 选流/质量 | download.py：select_bilibili_formats、audit_bilibili_quality |
| 成品规格 | download.py：probe_media_specs 与输出记录钩子 |
| 上下文参数 | download.py：extract_context_args；不要混淆 audit_context_args |
| 协议注册 | download.py：run_yt_dlp_api 调用 parallel_http_fd.install |
| 并发默认值、自适应块大小、重试/阈值 | [parallel_http_fd.py](../scripts/parallel_http_fd.py)：常量、install、real_download |
| 完成证明/台账 | parallel_http_fd.py：_ChunkLedger、real_download |
| 下载与校验 Range | parallel_http_fd.py：_probe、_fetch |
| 安全回退与残骸隔离 | parallel_http_fd.py：_fallback、_set_aside |

## 多连接实现

install 在构造 YoutubeDL 前向 yt-dlp 的 PROTOCOL_MAP 注册 http/https 下载器；不修改第三方源码，也不伪装成外部下载程序。
多连接默认开启；`DSH_PARALLEL_HTTP=0` 只是关闭自定义映射、退回原生的逃生门，不是高价值素材的必需配置或数据修复工具。
连接数与块大小上限分别通过 DSH_PARALLEL_CONN、DSH_PARALLEL_BLOCK_MB 调整。默认值、最小块、最小文件/块数和速率统计阈值仅在实现定义，不在本文件复制数值。
块大小根据总长、连接数与上下限自适应。Range 探测失败、文件过小或不值得并发时交回原生。性能受源、网络、文件规模与建连开销影响，不承诺固定吞吐。

## 台账与回退不变量

1. 每个 worker 使用独立文件句柄；校验 Content-Range 起点、终点，缺头或不匹配即失败。
2. 默认临时文件的运行时后缀 `.part.chunks` 是分块台账，不是预置输入文件。每块数据 fsync 成功才登记；台账先持久化再更新内存，并发登记串行化。
3. 预分配只负责文件长度，不证明任何块已下载。只复用匹配 URL、总长、块大小且文件长度符合的台账；文件被外部截短或台账不匹配时作废重下。
4. 完成须块集合齐全且文件长度正确；成功时先重命名再发 finished，清理台账。台账保留表示未正常完成，不应仅凭成品可播放认定完整。
5. 进入 `_fallback` 后，交原生前丢弃台账，将当时尚存于目标临时路径的残骸移离原路径；无法清场则失败。这不保证前置分支保留了原文件。continuedl=False 只是一层防线，原生自己的重试仍可能按长度续传。
6. 在不发生同名并发的前提下，成功隔离的文件使用唯一的运行时后缀 `.stale-<ts>`，发生命名冲突时追加序号；不自动清理其字节。重复回退会累积占盘，确认不需要后才可人工清理。
7. **不能靠 `--no-part` 保原件**：此时临时名就是成品名；只有进入 `_fallback` 时尚存的残骸才会尝试保存到唯一 `.stale-<ts>`（冲突时追加序号）。超长、台账创建失败、块校验失败等前置分支会先删除目标文件（删除失败可能仍有残留），原件可能已被删除或写入修改；隔离失败则不让原生接手。台账后缀此时附在该名字之后，并不一定包含 `.part`。
8. 标准输出目标或非字符串 filename 交回原生。回退实例继承进度钩子；同一输出名并发不保证语义，必须使用唯一名。

## 运行边界

- 台账不含内容校验和，第三方保留台账并等长改写文件时无法检测。必要时做媒体解码校验。
- 速率日志的 MB 是本次实际取回字节，不是文件总长；台账全命中会报告跳过，不报速率；低于实现统计阈值时不报速率。异常数字是排查信号，不是速度成绩。
- Windows 系统代理或环境配置可能影响 urllib/yt-dlp。连接代理失败时先核对实际代理配置，不断言固定端口永远存在；需要直连时使用单 token `--proxy=`，避免 PowerShell 丢弃独立空字符串。
- parallel_http_fd.py 需可从 scripts 目录导入；以其他方式嵌入时须自行确保导入路径。
- 当前解码器/格式名审计的边界见 [下游接口](../scripts/README.md#下游输出接口)，规格警告和解码错误不是同一种证据。

## 验证方法

只读参数帮助（不会请求媒体）：

```powershell
& "C:/Users/kangdy/.dsh/binaries/python/versions/3.13.12/python.exe" -m yt_dlp --help
```

包装器自己的帮助退出边界见[只读接口检查](../scripts/README.md#只读接口检查)。
维护下载器时可另行运行 [离线回归](../scripts/tests/parallel_http_fd_regress.py)：它启动本地 Range 服务器、创建临时媒体和测试文件，不是 --help 级只读检查。本次文档重构不运行；结果应以实际退出码与断言为准，不复制历史通过数。
真实站点下载、凭据恢复、默认合并、逃生门 A/B 和最终解码验收均需另外授权与适当样本；本次静态重构不执行，不把旧测速与历史通过记录当作现行验证。
解码验收使用已安装 FFmpeg 对实际成品全程解码并检查错误/退出码；不要只看 ffprobe 元数据或抽播。此处不提供指向不存在媒体文件的假命令。
