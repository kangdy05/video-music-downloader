> DEPRECATED: 本文仅作历史探索归档，现行规则与参数以 SKILL.md 为准。

# 一键下载与字幕脚本退休说明

决策 N03：download_and_subtitle.py 已退休，不作为受支持入口。现在用 bilingual-subtitle 技能。

## 退休理由

- 不处理多分P：固定临时名 _audio / _video / _subtitle 导致覆盖与静默丢条目。
- fetch_title 只取 stdout 第一行，会把包装器日志当标题。
- 在下载技能实现 ASR 与字幕封装编排，违反本技能“不做编排”的职责边界，形成双入口和参数重复维护。
- YouTube 公共参数把 android 扩散到普通媒体路径；现行策略只限字幕枚举/获取，不应沿用该旧实现。

同目录 download_and_subtitle.py 是原脚本的字节副本，仅用于历史追溯。
原 scripts/download_and_subtitle.py 暂留以避免打断基线考核或在途流程；由 Lead 在基线结束后删除。本轮未删除、未修改原件。

当前下载入口见 [SKILL.md](../../SKILL.md)；下载 + 字幕编排归 bilingual-subtitle，不为旧脚本建立平行新版本。
