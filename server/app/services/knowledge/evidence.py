"""机理智枢：依据判定（has_evidence）的多信号判据。

为什么不能只用单一余弦阈值
--------------------------
全部 26,448 个分块上实测（85 条探针：30 库内 + 30 库外 + 15 口语化 + 10 跨语言，见
``data/processed/embedding/_CALIBRATION.json``）：

| 分组 | top1 余弦范围 | 数量 |
|---|---|---|
| 库内（教材问法） | 0.868 ~ 0.939 | 30 |
| 库外（跨学科 + 同域缺失） | 0.733 ~ 0.862 | 30 |
| 跨语言（中文问英文资料） | 0.840 ~ 0.878 | 10 |

库内最低 0.868 与库外最高 0.862 只差 **0.006**。任何单一绝对阈值都在这条
窄缝里，语料稍一变化就会翻车——所以判定必须组合多个正交信号。

为什么旧判据会误拒「滚动轴承的失效形式」
----------------------------------------
旧 ``has_evidence`` 要求 ``rare_matched >= 1``（df ≤ 语料 2% 的稀有词）。
这句查询切出的二元组（滚动/动轴/轴承/承的/的失/失效/效形/形式）在两万多个
分块里每个都是高频词，df 全都远超 2%，于是 ``rare_matched = 0``，一条明明有
答案的问题被判成"无依据"。这不是阈值松紧问题，是判据选错了**信号类型**：
它在问"词罕不罕"，而这里要问"语义上有没有答案"。

判据（四条放行路径 + 两条否决）
--------------------------------
否决（优先于任何放行）：

- ``top1 < floor_cosine``：连勉强相关都算不上；
- ``global_unseen >= unseen_veto``：查询里一大半权重落在**整库从未出现**的
  词上（「伺服阀的零位漂移如何补偿」里的 伺服阀/零位/漂移）。注意这是
  语料级 df，不是候选级覆盖率——后者会把所有"中文查英文"的提问全部误杀。

放行路径：

1. **强语义**：``top1 >= strong_cosine``，**且**满足任一主题佐证：
   ``seen_coverage >= strong_coverage``（查询里语料中确实存在的词，被候选块
   覆盖的比例）或 ``global_unseen < strong_unseen``。加这条是因为库外里最像
   库内的几条（「超导磁悬浮轴承的工作原理」0.857、「齿轮箱故障诊断的
   特征频率提取」0.862）恰恰落在库内问题的余弦区间里；
2. **中语义 + 词法佐证**：``top1 >= weak_cosine`` 且 IDF 加权覆盖率
   ``>= weak_coverage`` 且稀有词 ``>= weak_rare``；
3. **跨语言**：查询含中文、而全库 top1 分块几乎不含中文（``cross_lingual``），
   ``top1 >= cross_cosine``，且 ``global_unseen < cross_unseen``
   （查询里的中文主题词多数在语料中出现过）。少了最后这道闸，
   「风力机翼型的气动优化设计」(gu=0.28) 这类"同域但库里没有"的提问会被放行；
   而沿用路径 2 的词法门槛则会把 10 条跨语言探针里的 5 条误拒；
4. **词法强证据**（向量索引不可用时的降级）：沿用旧 BM25 三条。

阈值来源：``python scripts/ops/cli.py evidence-scan`` 的网格扫描（见
``_CALIBRATION.json`` 的 ``threshold_scan``），不是拍脑袋。

已知局限（如实记录）
--------------------
库外探针里有 3 条仍被放行（拒答率 90%，达成目标但**余量为零**）：

- 「超导磁悬浮轴承的工作原理」0.857：命中了"轴承/工作原理"，seen_cov=1.00，
  而"超导/磁悬浮"整库不存在；
- 「风力机翼型的气动优化设计」0.857：top1 是英文块，被跨语言分支放行；
- 「增材制造中的翘曲变形如何抑制」0.854：同上，且库里确实有增材制造资料。

前两条是"同域、术语只在细节上不同"的提问，这个尺寸的模型分不开；
第三条严格说语料是覆盖了增材制造的，只是没细讲"翘曲变形"。
把 ``strong_cosine`` 提到 0.865 能拦住前两条，但跨语言放行率会从 90% 掉到
80%——用户明确要求跨语言可用，因此保留现在的取值。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Sequence

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Thresholds:
    """一组判定阈值（可整体替换，便于网格扫描与回归测试）。"""

    # 强语义：命中即放行（仍需主题佐证）
    strong_cosine: float = 0.855
    # 强语义的主题佐证：查询中"语料里存在"的词项被候选覆盖的比例
    strong_coverage: float = 0.15
    # 强语义的另一条主题佐证：全局未登录词率低于此值
    strong_unseen: float = 0.10
    # 中语义：还需要词法佐证
    weak_cosine: float = 0.815
    # 语义地板：低于此值直接拒
    floor_cosine: float = 0.760
    # 中语义路径要求的 IDF 加权覆盖率
    weak_coverage: float = 0.35
    # 中语义路径要求的稀有词命中数
    weak_rare: int = 1
    # 跨语言路径：中文查询 + 英文片段所需的余弦门槛
    cross_cosine: float = 0.820
    # 跨语言路径的第二道闸：**查询里的中文主题词必须多数在语料中出现**。
    # 没有这道闸时，「风力机翼型的气动优化设计」(global_unseen=0.28) 这类
    # "同域但库里没有"的提问会被跨语言分支放行——因为它的 top1 恰好是英文块。
    cross_unseen: float = 0.35
    # 全局未登录词否决线
    unseen_veto: float = 0.80

    def as_dict(self) -> dict:
        return {
            "strong_cosine": self.strong_cosine,
            "strong_coverage": self.strong_coverage,
            "strong_unseen": self.strong_unseen,
            "weak_cosine": self.weak_cosine,
            "floor_cosine": self.floor_cosine,
            "weak_coverage": self.weak_coverage,
            "weak_rare": self.weak_rare,
            "cross_cosine": self.cross_cosine,
            "cross_unseen": self.cross_unseen,
            "unseen_veto": self.unseen_veto,
        }


# 线上使用的阈值（标定结果）
THRESHOLDS = Thresholds()

# 参与"词法证据"统计的候选数（只看最前面的几条，避免靠长尾凑数）
LEX_TOP_N = 3

# 旧 BM25 判据（向量索引不可用时的降级路径），与 retrieval 保持一致
LEGACY_MIN_SCORE = 0.35
LEGACY_MIN_COVERAGE = 0.30


@dataclass(slots=True)
class EvidenceSignals:
    """一次查询的全部判定信号（同时用于标定脚本的逐条输出）。"""

    cosine_top1: float
    cosine_top5: float
    cosine_mean: float
    cosine_std: float
    margin: float
    z: float
    lex_coverage: float
    lex_rare: int
    lex_bm25: float
    unseen_share: float
    vector_used: bool
    global_unseen: float = 0.0
    cross_lingual: bool = False
    seen_coverage: float = 0.0

    def as_dict(self) -> dict:
        return {
            "cosine_top1": round(self.cosine_top1, 4),
            "cosine_top5": round(self.cosine_top5, 4),
            "cosine_mean": round(self.cosine_mean, 4),
            "cosine_std": round(self.cosine_std, 4),
            "margin": round(self.margin, 4),
            "z": round(self.z, 2),
            "lex_coverage": round(self.lex_coverage, 4),
            "lex_rare": self.lex_rare,
            "lex_bm25": round(self.lex_bm25, 3),
            "unseen_share": round(self.unseen_share, 4),
            "global_unseen": round(self.global_unseen, 4),
            "seen_coverage": round(self.seen_coverage, 4),
            "cross_lingual": self.cross_lingual,
            "vector_used": self.vector_used,
        }


def collect_signals(candidates: Sequence) -> EvidenceSignals | None:
    """从候选列表提取判定信号；空列表返回 None。"""
    rows = list(candidates)
    if not rows:
        return None
    best_cosine = max(rows, key=lambda row: row.cosine_top1)
    top_n = rows[:LEX_TOP_N]
    std = best_cosine.cosine_std
    return EvidenceSignals(
        cosine_top1=best_cosine.cosine_top1,
        cosine_top5=best_cosine.cosine_top5,
        cosine_mean=best_cosine.cosine_mean,
        cosine_std=std,
        margin=best_cosine.cosine_top1 - best_cosine.cosine_top5,
        z=(best_cosine.cosine_top1 - best_cosine.cosine_mean) / std if std > 1e-6 else 0.0,
        lex_coverage=max(row.weighted_coverage for row in top_n),
        lex_rare=max(row.rare_matched for row in top_n),
        lex_bm25=max(row.bm25_raw for row in top_n),
        unseen_share=max(row.unseen_share for row in top_n),
        vector_used=best_cosine.cosine_top1 > 0.0,
        global_unseen=best_cosine.global_unseen,
        cross_lingual=best_cosine.cross_lingual,
        seen_coverage=max(row.seen_coverage for row in top_n),
    )


def decide(
    signals: EvidenceSignals | None, thresholds: Thresholds = THRESHOLDS
) -> tuple[bool, str]:
    """返回 ``(是否有依据, 判定依据的原因)``。

    原因字符串直接写进日志与标定表，便于事后复核"为什么放行/拒答"。
    """
    if signals is None:
        return False, "无候选"
    if not signals.vector_used:
        return False, "向量不可用（由 legacy 规则判定）"

    # ---- 否决信号（优先于任何放行路径） ----
    if signals.cosine_top1 < thresholds.floor_cosine:
        return False, (
            f"语义过弱（top1={signals.cosine_top1:.3f} < {thresholds.floor_cosine}）"
        )
    if signals.global_unseen >= thresholds.unseen_veto:
        return False, f"查询词多不在语料中（global_unseen={signals.global_unseen:.2f}）"

    # ---- 放行路径 1：强语义 + 主题佐证 ----
    if signals.cosine_top1 >= thresholds.strong_cosine:
        if signals.seen_coverage >= thresholds.strong_coverage:
            return True, (
                f"强语义+主题覆盖（top1={signals.cosine_top1:.3f} ≥ "
                f"{thresholds.strong_cosine}，seen_cov={signals.seen_coverage:.2f} ≥ "
                f"{thresholds.strong_coverage}）"
            )
        if signals.global_unseen < thresholds.strong_unseen:
            return True, (
                f"强语义（top1={signals.cosine_top1:.3f} ≥ {thresholds.strong_cosine}，"
                f"global_unseen={signals.global_unseen:.2f} < {thresholds.strong_unseen}）"
            )

    # ---- 放行路径 2：中语义 + 词法佐证 ----
    if (
        signals.cosine_top1 >= thresholds.weak_cosine
        and signals.lex_coverage >= thresholds.weak_coverage
        and signals.lex_rare >= thresholds.weak_rare
    ):
        return True, (
            f"中语义+词法（top1={signals.cosine_top1:.3f} ≥ {thresholds.weak_cosine}，"
            f"cov={signals.lex_coverage:.2f}，rare={signals.lex_rare}）"
        )

    # ---- 放行路径 3：跨语言（中文问 → 英文片段） ----
    if (
        signals.cross_lingual
        and signals.cosine_top1 >= thresholds.cross_cosine
        and signals.global_unseen < thresholds.cross_unseen
    ):
        return True, (
            f"跨语言语义匹配（top1={signals.cosine_top1:.3f} ≥ "
            f"{thresholds.cross_cosine}，global_unseen={signals.global_unseen:.2f} < "
            f"{thresholds.cross_unseen}，中文查询命中英文片段）"
        )

    return False, (
        f"证据不足（top1={signals.cosine_top1:.3f}，cov={signals.lex_coverage:.2f}，"
        f"rare={signals.lex_rare}，seen_cov={signals.seen_coverage:.2f}，"
        f"global_unseen={signals.global_unseen:.2f}）"
    )


def decide_legacy(candidates: Sequence, min_score: float = LEGACY_MIN_SCORE) -> bool:
    """旧 BM25 判据（向量索引不可用时的降级）。"""
    if not candidates:
        return False
    best = max(candidates, key=lambda row: row.score)
    return (
        best.score >= min_score
        and best.significant_matched > 0
        and best.weighted_coverage >= max(LEGACY_MIN_COVERAGE, best.required_coverage)
        and best.rare_matched >= 1
    )


__all__ = [
    "LEGACY_MIN_COVERAGE",
    "LEGACY_MIN_SCORE",
    "LEX_TOP_N",
    "THRESHOLDS",
    "Thresholds",
    "EvidenceSignals",
    "collect_signals",
    "decide",
    "decide_legacy",
]
