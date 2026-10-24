# 下载技能框架

本文件只描述当前拓扑、职责与跨模块不变量；CLI 定义在[模块 README](scripts/README.md)，参数默认值只读实现。

## 目录拓扑

```text
video_music_downloader/
├─ SKILL.md
├─ APPENDIX.md
├─ DOWNLOAD-PATH.md               旧入口指针
├─ references/
│  ├─ authentication.md
│  └─ download-path.md
├─ scripts/
│  ├─ README.md
│  ├─ download.py
│  ├─ cdp_cookies.py
│  ├─ parallel_http_fd.py
│  ├─ blocklist.txt
│  ├─ download_and_subtitle.py     已退休，暂留原件
│  └─ tests/                     完整路径：scripts/tests/
│     └─ parallel_http_fd_regress.py
└─ history/                       非现行规则
```

目录树为职责视图，非完整文件清单；运行时 Cookie、缓存与 Python 字节码不列入。

## 模块职责表

| 模块 | 当前职责 | 定义/导航 |
|---|---|---|
| [download.py](scripts/download.py) | URL 审计、Cookie 恢复与隔离、黑名单、选流、调用 yt-dlp、B站尽力规格回验（不改变下载退出码） | [CLI 契约](scripts/README.md) |
| [cdp_cookies.py](scripts/cdp_cookies.py) | 从现有 CDP 浏览器导出指定域 Cookie | [认证](references/authentication.md) |
| [parallel_http_fd.py](scripts/parallel_http_fd.py) | HTTP Range 多连接、落盘台账、续传、原生回退 | [下载通路](references/download-path.md) |
| [blocklist.txt](scripts/blocklist.txt) | 下载拦截条目数据 | [拦截契约](scripts/README.md#黑名单) |
| [离线回归脚本](scripts/tests/parallel_http_fd_regress.py) | 本地 Range 服务器与下载器反例测试 | [验证方法](references/download-path.md#验证方法) |
| [download_and_subtitle.py](scripts/download_and_subtitle.py) | 已退休；原件仅为在途流程暂留，不是支持入口 | [退休说明](history/retired-2026-11-download-and-subtitle/WHY.md) |

一键字幕脚本已退休 → history 归档 → 现在用 bilingual-subtitle 技能；此处不编排下载、ASR、翻译或字幕封装。

## 不变量

1. 下载唯一生产入口为包装器；不得以裸下载器绕过审计与凭据隔离。
2. 分P范围和输出名必须显式确认；下载侧命名规则只在[模块契约](scripts/README.md#范围与唯一命名)定义，下游缓存身份由下游负责。
3. 下载完成不能由预分配文件长度证明；台账与落盘顺序由[下载实现](scripts/parallel_http_fd.py)维护。
4. 交付音质规则只在[模块契约](scripts/README.md#音频交付契约)定义，不把一次性 ASR 输入策略当成交付策略。
5. 认证失败、画质不足、回退与解码异常必须可见，不能用“有文件”替代质量验收。
6. 当前文档只写当前事实；实验、修复轮次、旧路线全部放 history，并带墓碑头。

## 维护定位

凭据候选与预检、选流、参数转发、成品回验在 download.py 对应函数；并发参数、Range 校验与台账在 parallel_http_fd.py。改动导航与边界见[下载通路](references/download-path.md)，不以易漂移的源码行号作为接口。
