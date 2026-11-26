# scripts/archive —— 一次性历史脚本

这里存放 2026-11-16 ~ 11-19 语料建设期用过的一次性脚本：OCR 纠错、语料清洗、
章节重绑、题目去重、数学渲染抽查等。它们**不是可复跑的工具链**，只作为当时
判据与处理过程的历史记录保留。

## 为什么归档而不是删除

- 这些脚本硬编码了当时的 doc id、`/tmp` 输入路径与课程 uuid，换库后无法直接运行；
- 它们是当时「哪条噪声用什么判据清掉」的唯一记录，删掉会丢失审计线索；
- 仍可运行的运维/转换脚本留在 `scripts/` 顶层（见下）。

## 当前仍在使用的脚本（`scripts/` 顶层）

| 脚本 | 用途 |
|---|---|
| `restart_api.sh` | 重启后端（按端口找 PID，不误杀 shell） |
| `reindex_all.py` | 按当前 `raw_text` 重建全库分块 |
| `build_vector_index.py` | 建立/增量更新本地向量索引 |
| `fetch_embedding_model.py` | 下载 granite embedding 模型权重 |
| `calibrate_evidence.py` | 依据判定阈值标定（`--course` 指定课程） |
| `step_to_glb.py` / `stl_to_glb.py` | CAD → GLB 转换 |
| `merge_glb_parts.py` / `rebase_glb_origins.py` | GLB 零件合并 / 回转件原点重定 |
| `verify_kinematics.mjs` / `check_parallelogram.mjs` / `probe_solver_robustness.mjs` | 运动学求解器验收 |

## 重要警告

`apply_ocr_fixes.py` 的 FIXES 表在 2026-11-18 曾包含单字 key（`机`、`4` 等），
把全库的「机构」「45 钢」替换成了「（见图）」。该次损坏在 2026-11-26 才被完整修复：
36,529 处占位符按上下文反向恢复为 `4` / `机` / `C` / `CE`，随后重建分块与向量索引。
**不要重新运行这个脚本**；它被归档正是因为表里仍有会命中正常文本的短 key
（例如已删除的 `CE`）。任何新的语料清洗都应写新的、带上下文校验的规则。

## 旧文档里的引用

`docx/DECISIONS.md`、`docx/知识库与RAG语料.md` 中出现的 `scripts/xxx.py` 路径是
历史记录，其中大部分现在位于本目录。历史文档不改写路径，以免抹掉当时的操作顺序。