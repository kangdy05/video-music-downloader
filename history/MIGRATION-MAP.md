> DEPRECATED: 本文仅作历史探索归档，现行规则与参数以 SKILL.md 为准。

# 文档迁移映射

本映射先于重写产出；区间以原稿为准。原稿整体保存以保留上下文，抽取后的当前说明不复制旧实验数值。范围仅限 video_music_downloader 文档。

## DOWNLOAD-PATH.md 逐节裁定

| 原区间 / 节 | 判定 | 当前落点 | 历史落点 |
|---|---|---|---|
| 1–7 前言 | 导航 | 原文件瘦身为指针 | DOWNLOAD-PATH.md 原稿 |
| 8–37 一：URL 旅程 | 当前模块职责；修正“仅转发白名单”过度概括 | APPENDIX.md 职责 + references/download-path.md | 原稿 |
| 38–82 二：协议表替换 | 当前机制 | references/download-path.md，参数值只读实现 | 原稿 |
| 83–103 三：多连接吞吐 | 单机实验，非普遍保证 | 不进入当前层 | 原稿 |
| 104–150 四：块大小 | 混合：自适应与逃生门为当前，速率/耗时表为实验 | references/download-path.md；默认值只链接实现 | 原稿含完整实验 |
| 151–164 五：句柄与 Range | 当前不变量 + 旧缺陷叙述 | references/download-path.md；上层仅导航 | 原稿含旧缺陷 |
| 165–397 五·1：事故/逐轮审核 | 历史；先抽取台账、fsync、清场、回退与日志语义 | references/download-path.md | 原稿保留全部复盘 |
| 398–413 六：改动导航 | 当前模块归属 | APPENDIX.md 与 references/download-path.md | 原稿 |
| 415–447 七：验证命令 | 当前验证方法；不保速度绝对门槛与固定断言数 | references/download-path.md（绝对路径；联网校验须另获授权） | 原稿 |
| 448–465 七：考核修正 | 历史修正过程 | 不进入当前层 | 原稿 |
| 466–487 八：分P | 当前接口 + 自纠历史；合并唯一定义 | scripts/README.md；APPENDIX 只引用 | 原稿保留误读/纠正过程 |
| 488–528 九：边界 | 当前语义 + 样例统计 | references/download-path.md；参数不重新定义 | 原稿保留实测故事 |

## SKILL.md 逐段裁定

| 原区间 | 当前落点 | 历史处理 |
|---|---|---|
| 1–23 入口/认证 | SKILL 导航；scripts/README 接口；references/authentication.md 认证细节 | 保存原稿 |
| 24–39 Cookie 失效考核 | 认证文档只留失效处置，不断言当前 Cookie 已过期 | 归原稿 |
| 40–67 音质与转码 | scripts/README 唯一下载质量契约 | 考核、误报故事归原稿 |
| 68–153 示例/格式/依赖/CDP | SKILL 确定性入口；scripts/README 参数归属；authentication 引用真实路径 | 重复命令不保留 |
| 154–191 probe | scripts/README 接口与当前局限 | 原始输出/背景归原稿 |
| 192–229 下游/范围 | scripts/README；编排和清理归 bilingual-subtitle | 原稿 |
| 230–252 playlist | scripts/README 当前有效行为 | 自纠与样本条数归原稿 |
| 253–305 命名/一键/台账 | scripts/README 命名；SKILL/APPENDIX 声明退休；download-path 台账 | 一键源码复制退休目录；原文件暂留 |
| 306–404 测评/四轮修复 | 仅抽取当前安全语义到 download-path | 原稿保留全部历时 |
| 405–421 重复示例 | 合并 SKILL 确定性入口；android 仅字幕获取 | 原稿 |

## 文件级处置

- DOWNLOAD-PATH.md 原地瘦身为指针，完整原稿归 history/DOWNLOAD-PATH.md。保留旧链接入口但不再维持第二份现行权威。
- SKILL.md 完整原稿归 history/SKILL-before-refactor.md。
- 根目录两组共十四份文档 .bak 移入 history/backups，保留字节；脚本及脚本备份不移动。
- scripts/download_and_subtitle.py 仅复制到 history/retired-2026-11-download-and-subtitle/，原件不删除。
- 本映射是实施记录，不是现行规则。
