#!/usr/bin/env python3
"""依据判定与融合权重的探针标定（可复跑）。

做什么
------
1. 用 60 条探针（30 条库内 + 30 条库外）逐条跑检索，输出
   query / top1 余弦 / top1 来源 / 词法信号 / 判定 / 期望 / 是否一致；
2. 扫描 ``(STRONG_COSINE, WEAK_COSINE, WEAK_COVERAGE, UNSEEN_VETO)`` 的
   阈值网格，找出满足「库外拒答率 ≥ 90% 且 库内放行率 ≥ 90%」且余量最大的组合；
3. 扫描融合权重 ``(ALPHA, BETA)``，用 top-1 命中率 + MRR 评价排序质量；
4. 把全部结果写进 ``data/processed/embedding/_CALIBRATION.json``。

为什么必须在这个库上跑
----------------------
语料规模直接决定余弦的绝对值分布：块越多，库外问题越容易撞到一条"含糊相近"
的块，top1 越高。用模型卡或别人的数字做阈值，必然在 29k 块的库上失效。

用法
----
    .venv/bin/python scripts/ops/indexing/calibrate_evidence.py --db data/mechmind_dev.db
    .venv/bin/python scripts/ops/indexing/calibrate_evidence.py --db data/mechmind_dev.db --scan
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import time
from pathlib import Path

PROJ = Path(__file__).resolve().parents[3]
SERVER = PROJ / "server"
sys.path.insert(0, str(SERVER))

OUT_DIR = PROJ / "data" / "processed" / "embedding"
OUT_FILE = OUT_DIR / "_CALIBRATION.json"

# ---------------------------------------------------------------------------
# 探针集
# ---------------------------------------------------------------------------
# 库内探针：覆盖「机械原理」9 章 + 「机械设计」15 章，每条标注正确答案应该
# 落在哪个知识点（用文档标题或章节关键词匹配，用于算命中率，不用于阈值标定）。
# 刻意包含任务书点名的「滚动轴承的失效形式」这类全是高频词、旧判据必拒的问法。
INSIDE_PROBES: list[dict] = [
    {"q": "滚动轴承的失效形式", "chapter": "滚动轴承", "must": "疲劳"},
    {"q": "齿轮的失效形式有哪些", "chapter": "齿轮传动", "must": "失效"},
    {"q": "带传动的弹性滑动是怎么产生的", "chapter": "带传动", "must": "弹性滑动"},
    {"q": "螺栓预紧力的控制方法", "chapter": "螺纹连接", "must": "预紧力"},
    {"q": "轴的结构设计原则", "chapter": "轴", "must": "轴"},
    {"q": "滚动轴承的寿命计算", "chapter": "滚动轴承", "must": "寿命"},
    {"q": "蜗杆传动的效率与热平衡", "chapter": "蜗杆传动", "must": "效率"},
    {"q": "平键连接的强度校核", "chapter": "键连接", "must": "键"},
    {"q": "周期性速度波动如何调节", "chapter": "速度波动", "must": "速度波动"},
    {"q": "刚性转子的动平衡计算", "chapter": "机械的平衡", "must": "平衡"},
    {"q": "凸轮机构推杆的常用运动规律", "chapter": "凸轮", "must": "运动规律"},
    {"q": "曲柄存在的条件与死点位置", "chapter": "连杆", "must": "曲柄"},
    {"q": "机构的自锁现象与摩擦角", "chapter": "自锁", "must": "自锁"},
    {"q": "定轴轮系的传动比计算", "chapter": "轮系", "must": "传动比"},
    {"q": "V带传动的设计步骤", "chapter": "带传动", "must": "V带"},
    {"q": "链传动的运动不均匀性", "chapter": "链传动", "must": "链传动"},
    {"q": "滑动轴承的失效形式有哪些", "chapter": "滑动轴承", "must": "失效"},
    {"q": "齿轮齿面接触疲劳强度的计算公式", "chapter": "齿轮传动", "must": "接触"},
    {"q": "螺纹连接的防松措施", "chapter": "螺纹连接", "must": "防松"},
    {"q": "联轴器类型的选择依据", "chapter": "联轴器", "must": "联轴器"},
    {"q": "轴的当量弯矩是怎么算的", "chapter": "轴", "must": "弯矩"},
    {"q": "圆柱螺旋弹簧的刚度计算", "chapter": "弹簧", "must": "弹簧"},
    {"q": "过盈连接的装配方法", "chapter": "过盈连接", "must": "过盈"},
    {"q": "闭式齿轮传动的主要失效形式", "chapter": "齿轮传动", "must": "失效"},
    {"q": "滚动轴承当量动载荷的计算", "chapter": "滚动轴承", "must": "当量动载荷"},
    {"q": "蜗杆传动为什么要进行热平衡计算", "chapter": "蜗杆传动", "must": "热平衡"},
    {"q": "疲劳曲线的意义与疲劳极限", "chapter": "疲劳强度", "must": "疲劳"},
    {"q": "应力集中对疲劳强度的影响", "chapter": "疲劳强度", "must": "应力集中"},
    {"q": "凸轮机构的压力角与基圆半径", "chapter": "凸轮", "must": "压力角"},
    {"q": "机械效率的计算方法", "chapter": "效率", "must": "效率"},
]

# 库内口语化问法：学生真实会这么问，但与教材措辞差别很大。
# 这一组**只统计放行率**（不参与阈值标定），用来说明判据没有变成"只会答教材原话"。
COLLOQUIAL_PROBES: list[dict] = [
    {"q": "轴承用久了为什么会坏", "chapter": "轴承"},
    {"q": "齿轮为什么会断齿", "chapter": "齿轮"},
    {"q": "皮带打滑怎么办", "chapter": "带传动"},
    {"q": "螺丝拧多紧才合适", "chapter": "螺纹"},
    {"q": "轴怎么设计才不容易断", "chapter": "轴"},
    {"q": "轴承能转多久", "chapter": "轴承"},
    {"q": "蜗杆传动为什么发热厉害", "chapter": "蜗杆"},
    {"q": "键会不会被剪断", "chapter": "键"},
    {"q": "机器运转时速度忽快忽慢怎么办", "chapter": "速度波动"},
    {"q": "转子不平衡会怎样", "chapter": "平衡"},
    {"q": "凸轮是干什么用的", "chapter": "凸轮"},
    {"q": "什么情况下机构会卡死", "chapter": "自锁"},
    {"q": "齿轮箱里的油有什么用", "chapter": "润滑"},
    {"q": "弹簧软硬由什么决定", "chapter": "弹簧"},
    {"q": "联轴器怎么挑", "chapter": "联轴器"},
]

# 库外探针：跨学科（音乐/医学/法律/编程/历史/文学/金融）+ 同域但库里确实没有的。
# 「同域但没有」这一类最重要：它们和库内问题长得几乎一样，是判据的主要压力点。
OUTSIDE_PROBES: list[dict] = [
    {"q": "音乐理论中的和声学原理", "kind": "跨学科"},
    {"q": "红楼梦的作者是谁", "kind": "跨学科"},
    {"q": "量子纠缠的退相干时间", "kind": "跨学科"},
    {"q": "如何用Python写一个网络爬虫", "kind": "跨学科"},
    {"q": "股票市场的技术分析指标", "kind": "跨学科"},
    {"q": "细胞有丝分裂的各个时期", "kind": "跨学科"},
    {"q": "高血压的药物治疗方案", "kind": "跨学科"},
    {"q": "民事诉讼的举证责任分配", "kind": "跨学科"},
    {"q": "唐朝安史之乱的起因", "kind": "跨学科"},
    {"q": "红烧肉的做法步骤", "kind": "跨学科"},
    {"q": "莎士比亚四大悲剧的主题", "kind": "跨学科"},
    {"q": "机器学习的梯度下降算法", "kind": "跨学科"},
    {"q": "大气层臭氧空洞的成因", "kind": "跨学科"},
    {"q": "中国古典园林的造景手法", "kind": "跨学科"},
    {"q": "货币政策的传导机制", "kind": "跨学科"},
    {"q": "谐波减速器柔轮的材料选择", "kind": "同域缺失"},
    {"q": "磁流变阻尼器的结构设计", "kind": "同域缺失"},
    {"q": "形状记忆合金在机械中的应用", "kind": "同域缺失"},
    {"q": "超导磁悬浮轴承的工作原理", "kind": "同域缺失"},
    {"q": "伺服阀的零位漂移如何补偿", "kind": "同域缺失"},
    {"q": "机器人雅可比矩阵与奇异位形", "kind": "同域缺失"},
    {"q": "齿轮箱故障诊断的特征频率提取", "kind": "同域缺失"},
    {"q": "风力机翼型的气动优化设计", "kind": "同域缺失"},
    {"q": "质子交换膜燃料电池的流道设计", "kind": "同域缺失"},
    {"q": "增材制造中的翘曲变形如何抑制", "kind": "同域缺失"},
    {"q": "锂电池极片的涂布工艺参数", "kind": "同域缺失"},
    {"q": "五轴机床的RTCP功能原理", "kind": "同域缺失"},
    {"q": "光伏组件的PID衰减机理", "kind": "同域缺失"},
    {"q": "液压系统的负载敏感控制", "kind": "同域缺失"},
    {"q": "机械臂的轨迹规划与五次多项式插值", "kind": "同域缺失"},
]

# 公式检索专项探针（P5）
FORMULA_PROBES: list[dict] = [
    # 注意：这里的口径是「top1 含公式痕迹」（等号 / 希腊字母 / 上下标标记），
    # 不是「top1 是 LaTeX 块」。主课程 course_6989... 里只有 1 个 `$$` 块，
    # 用 LaTeX 口径统计会恒为 0，没有意义。真正的公式块（244 个）在孤儿课程
    # `course_617d2c61197546309998` 里，那门口的实测（top1 命中 11/12）
    # 见 data/processed/embedding/_BENCHMARK.md §5.2，需单独脚本跑。
    {"q": "齿面接触强度公式"},
    {"q": "弯曲疲劳强度计算公式"},
    {"q": "Fd=Fr/(2Y)"},
    {"q": "螺栓预紧力计算公式"},
    {"q": "带传动的欧拉公式"},
    {"q": "平键连接的挤压强度公式"},
    {"q": "轴的当量弯矩公式"},
    {"q": "蜗杆传动的传动比公式"},
    {"q": "齿轮分度圆直径计算公式"},
    {"q": "梁的弯曲应力公式 σ=My/I"},
    {"q": "σH"},
    {"q": "弹簧刚度计算公式"},
]

# 中文查英文资料的专项探针（缺陷 3）
CROSSLINGUAL_PROBES: list[dict] = [
    {"q": "硬度测试的方法有哪些", "must_doc": "Hardness Testing of Materials"},
    {"q": "洛氏硬度试验的压头是什么", "must_doc": "Hardness Testing of Materials"},
    {"q": "金属切削中的切削力如何计算", "must_doc": "Metal Cutting"},
    {"q": "砂型铸造的工艺流程", "must_doc": "Sand Casting"},
    {"q": "钢的淬透性如何测定", "must_doc": "Hardenability"},
    {"q": "金属的固态扩散 mechanism", "must_doc": "Solid State Diffusion"},
    {"q": "增材制造的材料与工艺", "must_doc": "Additive Manufacturing"},
    {"q": "焊接接头的类型有哪些", "must_doc": "Welding"},
    {"q": "弹性体的机械设计手册", "must_doc": "Elastomers"},
    {"q": "机械图纸的识读方法", "must_doc": "Blueprint"},
]


def _load_modules(db: str):
    """按指定库初始化 app 模块（必须在 import app 之前设环境变量）。"""
    if db:
        os.environ["MECHMIND_DB_PATH"] = db
    from app.db import engine, init_db
    from app.services.knowledge import embedding, evidence, hybrid, retrieval, scope, vector_index

    init_db(seed_admin=False)
    return {
        "engine": engine,
        "embedding": embedding,
        "evidence": evidence,
        "hybrid": hybrid,
        "retrieval": retrieval,
        "scope": scope,
        "vector_index": vector_index,
    }


# 标定范围：默认全库可见语料（学习助手实际使用的 GLOBAL_VISIBLE），
# 传 --course 时收窄到单门课程。旧实现写死一个课程 uuid，课程体系重建后必然 0 命中。
SCOPE = None

# "试题/习题类资料"的标题特征。用于缺陷 1（同义问法被题目块压过）的量化：
# 只统计 top1 的资料类型，不判断内容对不对——内容对错另有 chapter/must 两项指标。
EXAM_PATTERN = re.compile(r"试题|题库|真题|练习|模拟试卷|习题集|习题课|作业")

# 跨语言探针的召回窗口。注意 hybrid.search_hybrid 的返回长度是
# max(top_k, RECALL_K)=50，统计"top10 命中率"必须自己切片。
RECALL_WINDOW = 50

# 同义问法配对：同一知识点的两种问法，理想情况下 top1 应落在同一块。
# 注意这个指标的绝对值很低（纯 BM25 是 1/10）——它衡量的是"用户换个问法
# 会不会拿到另一份资料的答案"，不是正确率。
PARAPHRASE_PAIRS: list[tuple[str, str]] = [
    ("齿轮的失效形式有哪些", "齿轮传动的失效形式"),
    ("滚动轴承的失效形式", "滚动轴承失效形式"),
    ("带传动的弹性滑动", "带传动为什么会有弹性滑动"),
    ("螺栓预紧力的控制方法", "螺栓预紧力怎么控制"),
    ("轴的结构设计原则", "轴的结构设计要注意什么"),
    ("平键连接的强度校核", "平键连接怎么校核强度"),
    ("蜗杆传动的效率与热平衡", "蜗杆传动为什么发热"),
    ("滚动轴承的寿命计算", "轴承寿命怎么算"),
    ("凸轮机构的压力角与基圆半径", "凸轮压力角和基圆半径的关系"),
    ("V带传动的设计步骤", "V带传动怎么设计"),
]


def _run_probe(mods, session, probe: dict) -> dict:
    retrieval = mods["retrieval"]
    evidence = mods["evidence"]
    hybrid = mods["hybrid"]
    vector_index = mods["vector_index"]

    # --- 改前基线：纯 BM25 检索 + 旧判据（同一探针上跑一遍，供前后对比）---
    # 用纯 BM25 而不是"融合后只取 BM25 分量"：缺陷 1/2 的原始表现就是旧管线，
    # 只有重跑旧管线才能给出诚实的"改前"数字（含 top1 文档与是否误拒）。
    legacy = hybrid.bm25_only(session, SCOPE, probe["q"], top_k=10)
    legacy_passed = evidence.decide_legacy(legacy)
    legacy_top1 = legacy[0].title if legacy else ""

    t0 = time.time()
    candidates = hybrid.search_hybrid(session, SCOPE, probe["q"], top_k=50)
    elapsed = (time.time() - t0) * 1000
    used_vector = candidates is not None
    if candidates is None:
        candidates = hybrid.bm25_only(session, SCOPE, probe["q"], top_k=50)
    candidates = candidates[:10]

    signals = evidence.collect_signals(candidates)
    if used_vector:
        passed, reason = evidence.decide(signals)
    else:
        passed = evidence.decide_legacy(candidates)
        reason = "legacy BM25 判据"

    top = candidates[0] if candidates else None
    # top1 是否落在预期章节：用文档标题 + 正文关键词双重匹配
    top_hit = False
    if top is not None:
        chapter = probe.get("chapter") or ""
        text = top.text[:800]
        top_hit = bool(chapter and (chapter in top.title or chapter in text))
    must_hit = bool(
        top is not None
        and probe.get("must")
        and (probe["must"] in top.text[:600] or probe["must"] in top.title)
    )
    return {
        "q": probe["q"],
        "kind": probe.get("kind", "库内"),
        "chapter": probe.get("chapter", ""),
        "top1_doc": top.title if top else "",
        "top1_chunk": top.chunk_id if top else None,
        "top1_excerpt": (top.text[:120] if top else ""),
        "top1_chapter_hit": top_hit,
        "top1_must_hit": must_hit,
        "cosine": round(top.cosine, 4) if top else 0.0,
        "signals": signals.as_dict() if signals else {},
        "passed": passed,
        "reason": reason,
        "latency_ms": round(elapsed, 1),
        "vector_used": used_vector,
        # 改前基线（纯 BM25 + 旧判据），用于报告里的"改前 vs 改后"
        "legacy": {
            "top1_doc": legacy_top1,
            "passed": legacy_passed,
            "top1_is_exam": bool(re.search(EXAM_PATTERN, legacy_top1)),
            "top1_chapter_hit": bool(
                legacy
                and probe.get("chapter")
                and (probe["chapter"] in legacy_top1 or probe["chapter"] in legacy[0].text[:800])
            ),
            "top1_must_hit": bool(
                legacy
                and probe.get("must")
                and (probe["must"] in legacy[0].text[:600] or probe["must"] in legacy_top1)
            ),
        },
        "top1_is_exam": bool(re.search(EXAM_PATTERN, top.title if top else "")),
    }


def _accuracy(rows: list[dict]) -> dict:
    if not rows:
        return {}
    return {
        "chapter_hit_rate": round(sum(r["top1_chapter_hit"] for r in rows) / len(rows), 4),
        "must_hit_rate": round(sum(r["top1_must_hit"] for r in rows) / len(rows), 4),
        "avg_latency_ms": round(statistics.mean(r["latency_ms"] for r in rows), 1),
    }


def _pass_rate(rows: list[dict], side: str | None) -> float:
    """放行率。``side='legacy'`` 时取改前基线，``None`` 取当前判据。"""
    if not rows:
        return 0.0
    if side == "legacy":
        return round(sum(r["legacy"]["passed"] for r in rows) / len(rows), 4)
    return round(sum(r["passed"] for r in rows) / len(rows), 4)


def _refuse_rate(rows: list[dict], side: str | None) -> float:
    """拒答率（= 1 - 放行率），用于库外探针。"""
    return round(1.0 - _pass_rate(rows, side), 4)


def _exam_rate(rows: list[dict], side: str | None) -> float:
    """top1 落在"试题/习题类资料"的比例（缺陷 1 的量化指标）。"""
    if not rows:
        return 0.0
    if side == "legacy":
        return round(sum(r["legacy"]["top1_is_exam"] for r in rows) / len(rows), 4)
    return round(sum(r["top1_is_exam"] for r in rows) / len(rows), 4)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="依据判定与融合权重标定")
    parser.add_argument("--db", default=str(PROJ / "server/data/mechmind_dev.db"))
    parser.add_argument("--scan", action="store_true", help="扫描阈值与权重网格")
    parser.add_argument("--out", default=str(OUT_FILE))
    parser.add_argument("--frozen", action="store_true",
                        help="使用当前阈值（标定完成后的复跑验证）")
    parser.add_argument("--course", default=None,
                        help="只标定某门课程（默认全库可见语料）")
    args = parser.parse_args(argv)
    global SCOPE

    db_path = Path(args.db)
    if not db_path.is_absolute():
        db_path = PROJ / "server" / db_path if not db_path.exists() else db_path
    if not db_path.exists():
        print(
            f"数据库不存在：{db_path}\n"
            "这个脚本会写入 mm_chunk_vector / 读全量分块，**不要直接指向主库**。\n"
            "先复制一份开发副本：\n"
            "  cp server/data/mechmind.db server/data/mechmind_dev.db\n"
            "（或加 --db 指到一个已有的副本）",
            file=sys.stderr,
        )
        return 2

    mods = _load_modules(str(db_path))
    evidence = mods["evidence"]
    hybrid = mods["hybrid"]
    if args.course:
        SCOPE = mods["scope"].for_course(args.course)
        print(f"标定范围：课程 {args.course}")
    else:
        SCOPE = mods["scope"].GLOBAL_VISIBLE
        print("标定范围：全库已发布课程")
    from sqlmodel import Session

    state = None
    with Session(mods["engine"]) as session:
        state = mods["vector_index"].index_state(session)
        print(f"向量索引：{state['vector_count']}/{state['chunk_count']} 块")
        if state["missing"]:
            print(f"警告：还有 {state['missing']} 块没有向量，先跑 build_vector_index.py")

        # ---- 1. 逐条探针 -------------------------------------------------
        inside_rows, outside_rows = [], []
        for index, probe in enumerate(INSIDE_PROBES, 1):
            row = _run_probe(mods, session, probe)
            inside_rows.append(row)
            print(
                f"[库内 {index:02d}/30] cos={row['signals'].get('cosine_top1', 0):.3f} "
                f"{'放行' if row['passed'] else '拒答'} | {row['q'][:28]:28s} | "
                f"{row['top1_doc'][:24]}"
            )
        for index, probe in enumerate(OUTSIDE_PROBES, 1):
            row = _run_probe(mods, session, probe)
            outside_rows.append(row)
            print(
                f"[库外 {index:02d}/30] cos={row['signals'].get('cosine_top1', 0):.3f} "
                f"{'放行' if row['passed'] else '拒答'} | {row['q'][:28]:28s} | "
                f"{row['top1_doc'][:24]}"
            )

        # ---- 2. 当前阈值的成绩 ------------------------------------------
        pass_rate = sum(r["passed"] for r in inside_rows) / len(inside_rows)
        refuse_rate = sum(not r["passed"] for r in outside_rows) / len(outside_rows)
        colloquial_rows = [_run_probe(mods, session, probe) for probe in COLLOQUIAL_PROBES]
        colloquial_rate = sum(r["passed"] for r in colloquial_rows) / len(colloquial_rows)
        print(
            f"\n库内放行率 {pass_rate:.1%} / 库外拒答率 {refuse_rate:.1%} / "
            f"口语化问法放行率 {colloquial_rate:.1%}"
        )

        # ---- 3. 阈值网格扫描 --------------------------------------------
        scan_inside = [
            r["signals"] for r in inside_rows if r["signals"].get("vector_used")
        ]
        scan_outside = [
            r["signals"] for r in outside_rows if r["signals"].get("vector_used")
        ]
        scan_cross = [
            r["signals"]
            for r in [*(_run_probe(mods, session, probe) for probe in CROSSLINGUAL_PROBES)]
            if r["signals"].get("vector_used")
        ]
        grid = []
        if args.scan:
            from app.services.knowledge.evidence import Thresholds

            print("\n扫描阈值网格…")
            for strong in (0.845, 0.850, 0.855, 0.860, 0.865):
                for cross_t in (0.0, 0.820, 0.830, 0.835, 0.840):
                    for veto in (0.55, 0.60, 0.70, 0.80, 0.90):
                        solo = Thresholds(
                            strong_cosine=strong,
                            weak_cosine=0.815,
                            floor_cosine=0.760,
                            weak_coverage=0.45,
                            weak_rare=1,
                            cross_cosine=cross_t or 2.0,
                            unseen_veto=veto,
                        )
                        inside_rate = sum(
                            evidence.decide(_as_signals(row), solo)[0]
                            for row in scan_inside
                        ) / max(1, len(scan_inside))
                        outside_rate = sum(
                            not evidence.decide(_as_signals(row), solo)[0]
                            for row in scan_outside
                        ) / max(1, len(scan_outside))
                        cross_rate = sum(
                            evidence.decide(_as_signals(row), solo)[0]
                            for row in scan_cross
                        ) / max(1, len(scan_cross))
                        grid.append(
                            {
                                "strong": strong,
                                "cross": cross_t,
                                "veto": veto,
                                "inside": round(inside_rate, 4),
                                "outside": round(outside_rate, 4),
                                "cross_lingual": round(cross_rate, 4),
                                "min_margin": round(
                                    min(inside_rate - 0.90, outside_rate - 0.90), 4
                                ),
                            }
                        )
            grid.sort(
                key=lambda row: (row["min_margin"], row["cross_lingual"], row["outside"]),
                reverse=True,
            )
            print("\n帕累托前沿（每个跨语言门槛下最好的一组；cross=0 表示关闭该分支）：")
            best_by_cross: dict[float, dict] = {}
            for row in grid:
                current = best_by_cross.get(row["cross"])
                if current is None or row["min_margin"] > current["min_margin"]:
                    best_by_cross[row["cross"]] = row
            for cross_t, row in sorted(best_by_cross.items()):
                print(
                    f"  cross={cross_t:<5} strong={row['strong']} veto={row['veto']} → "
                    f"库内 {row['inside']:.1%} / 库外 {row['outside']:.1%} / "
                    f"跨语言 {row['cross_lingual']:.0%}"
                )
            print("\n全部组合里库内/库外都 ≥90% 且跨语言 ≥90% 的：")
            for row in [
                g for g in grid if g["min_margin"] >= 0 and g["cross_lingual"] >= 0.9
            ][:5]:
                print(
                    f"  strong={row['strong']} cross={row['cross']} veto={row['veto']} → "
                    f"库内 {row['inside']:.1%} / 库外 {row['outside']:.1%} / "
                    f"跨语言 {row['cross_lingual']:.0%}"
                )

        # ---- 3b. 融合参数扫描（α / RRF A-B）-------------------------------
        weight_grid: list[dict] = []
        # 关键：必须在**完整并集**上比较。早期版本用 search_hybrid(top_k=10)
        # 再截前 10 条，等于在已按旧公式排好序的 50 条里重排，结论完全失真
        # （当时误判 RRF 更好，实际加权分数更优）。
        if args.scan:
            print("\n融合参数扫描（在完整并集上评估；英文 top5 = 10 条跨语言探针里"
                  "目标英文资料进前 5 的条数）")

            def evaluate(fusion: str, alpha: float, rrf_k: int = 10) -> dict:
                rows_cache = {}

                def run(q: str):
                    if q not in rows_cache:
                        rows_cache[q] = hybrid.search_hybrid(
                            session, SCOPE, q, top_k=RECALL_WINDOW,
                            fusion=fusion, alpha=alpha, rrf_k=rrf_k,
                        ) or []
                    return rows_cache[q]

                chapter = must = exam = 0
                for probe in INSIDE_PROBES:
                    rows = run(probe["q"])[:10]
                    if not rows:
                        continue
                    top = rows[0]
                    chapter += bool(
                        probe.get("chapter")
                        and (probe["chapter"] in top.title or probe["chapter"] in top.text[:800])
                    )
                    must += bool(
                        probe.get("must")
                        and (probe["must"] in top.text[:600] or probe["must"] in top.title)
                    )
                    exam += bool(EXAM_PATTERN.search(top.title))
                cross5 = 0
                for probe in CROSSLINGUAL_PROBES:
                    ranked = run(probe["q"])[:5]
                    cross5 += any(
                        probe["must_doc"].lower() in (row.title or "").lower()
                        for row in ranked
                    )
                refused = 0
                for probe in OUTSIDE_PROBES:
                    signals = evidence.collect_signals(run(probe["q"])[:10])
                    refused += 0 if (signals and evidence.decide(signals)[0]) else 1
                same = 0
                for left, right in PARAPHRASE_PAIRS:
                    a, b = run(left), run(right)
                    same += bool(a and b and a[0].chunk_id == b[0].chunk_id)
                return {
                    "fusion": fusion,
                    "alpha": alpha,
                    "rrf_k": rrf_k,
                    "chapter": round(chapter / len(INSIDE_PROBES), 4),
                    "must": round(must / len(INSIDE_PROBES), 4),
                    "exam": round(exam / len(INSIDE_PROBES), 4),
                    "cross5": cross5,
                    "refused": refused,
                    "same_pair": same,
                }

            # 只扫 7 个点：0.4~0.9 之间的差异在 30 条探针上是 ±1 条的噪声，
            # 加密网格没有信息量，只会让这一步从 3 分钟变成 10 分钟。
            for alpha in (0.0, 0.2, 0.4, 0.5, 0.6, 0.8, 1.0):
                row = evaluate("score", alpha)
                weight_grid.append(row)
                print(
                    f"  分数 α={alpha:.1f} | 库外拒 {row['refused']}/30 | 章节 {row['chapter']:.0%}"
                    f" | 必含 {row['must']:.0%} | 试题 {row['exam']:.0%}"
                    f" | 英文top5 {row['cross5']}/10 | 同义 {row['same_pair']}"
                )
            for rrf_k in (10,):
                for alpha in (0.5, 0.6):
                    row = evaluate("rrf", alpha, rrf_k)
                    weight_grid.append(row)
                    print(
                        f"  RRF K={rrf_k} α={alpha:.1f} | 库外拒 {row['refused']}/30 | 章节 {row['chapter']:.0%}"
                        f" | 必含 {row['must']:.0%} | 试题 {row['exam']:.0%}"
                        f" | 英文top5 {row['cross5']}/10 | 同义 {row['same_pair']}"
                    )
            # 选优规则：先满足库外拒答 >=27 且库内必含 >=100%，再看英文 top5，
            # 最后看试题类 top1（越低越好）。这是标定用的规则，写进报告。
            eligible = [
                row for row in weight_grid
                if row["refused"] >= 27 and row["must"] >= 0.999
            ]
            eligible.sort(key=lambda row: (-row["cross5"], row["exam"], -row["chapter"]))
            print("\n  满足「库外拒答≥27/30 且 必含词 100%」的配置，按英文top5 ↑ / 试题类↓ 排序：")
            for row in eligible[:6]:
                print(
                    f"    {row['fusion']:5s} α={row['alpha']:.1f} K={row['rrf_k']:2d}"
                    f" | 英文top5 {row['cross5']}/10 试题 {row['exam']:.0%}"
                    f" 章节 {row['chapter']:.0%} 库外 {row['refused']}/30"
                )
            print(
                f"  → 线上采用 分数融合 α={hybrid.ALPHA}"
                f"（见 server/app/services/knowledge/hybrid.py 的 ALPHA/BETA）"
            )

        # ---- 4. 公式与跨语言专项 ----------------------------------------
        # 公式口径：top1 正文里是否出现公式痕迹（等号/希腊字母/斜体变量）。
        # 不用 LaTeX 口径，因为可见课程里只有 1 个 $$ 块（见 FORMULA_PROBES 注释）。
        import re as _re

        _formula_trace = _re.compile(r"[=＝σφτδωαβμ]|\\(frac|sqrt)")
        formula_rows = []
        for probe in FORMULA_PROBES:
            row = _run_probe(mods, session, {"q": probe["q"], "must": ""})
            top = mods["retrieval"].search(session, SCOPE, probe["q"], top_k=1)
            row["top1_formula_trace"] = bool(top and _formula_trace.search(top[0].text[:800]))
            formula_rows.append(row)
        cross_rows = []
        for probe in CROSSLINGUAL_PROBES:
            row = _run_probe(mods, session, {"q": probe["q"], "must": ""})
            row["expected_doc"] = probe["must_doc"]
            row["doc_hit"] = probe["must_doc"].lower() in (row["top1_doc"] or "").lower()
            # 注意：search_hybrid 的返回长度是 max(top_k, RECALL_K)=50，
            # 所以必须显式切片，否则"top10 命中率"其实是 top50。
            # （本脚本早期版本没切，把 10/10 当成 top10，实际是 top50。）
            ranked = hybrid.search_hybrid(session, SCOPE, probe["q"], top_k=RECALL_WINDOW) or []
            titles = [c.title or "" for c in ranked[:RECALL_WINDOW]]
            row["recall_window"] = RECALL_WINDOW

            def _rank(limit: int) -> int:
                lowered = [t.lower() for t in titles[:limit]]
                target = probe["must_doc"].lower()
                for position, title in enumerate(lowered, 1):
                    if target in title:
                        return position
                return 0

            row["doc_rank"] = _rank(RECALL_WINDOW)
            row["doc_hit_top3"] = 0 < _rank(3) <= 3
            row["doc_hit_top5"] = 0 < _rank(5) <= 5
            row["doc_hit_top10"] = 0 < _rank(10) <= 10
            row["doc_hit_window"] = bool(row["doc_rank"])
            # 改前基线：纯 BM25（同窗口）能不能召回这条英文资料
            legacy_ranked = hybrid.bm25_only(
                session, SCOPE, probe["q"], top_k=RECALL_WINDOW
            )
            legacy_target = probe["must_doc"].lower()
            row["legacy_doc_rank"] = next(
                (
                    position
                    for position, cand in enumerate(legacy_ranked, 1)
                    if legacy_target in (cand.title or "").lower()
                ),
                0,
            )
            cross_rows.append(row)

        print("\n公式探针（top1 正文含公式痕迹 = 等号/希腊字母；"
              "真正的 LaTeX 块在主课程里只有 1 个）：")
        for row in formula_rows:
            print(
                f"  {'命中' if row['top1_formula_trace'] else '未中'}"
                f" | {'放行' if row['passed'] else '拒答'}"
                f" | {row['q'][:24]:24s} | cos={row['signals'].get('cosine_top1', 0):.3f}"
                f" | {row['top1_doc'][:28]}"
            )
        print("\n跨语言（中文查英文）探针，rank = 该英文资料在融合结果中的名次：")
        for row in cross_rows:
            print(
                f"  rank={row['doc_rank']:>2} | {row['q'][:24]:24s} → "
                f"{row['expected_doc'][:28]:28s} | top1={row['top1_doc'][:24]}"
            )
        print(
            f"  top1 {sum(r['doc_hit'] for r in cross_rows)}/{len(cross_rows)}"
            f" / top5 {sum(r['doc_hit_top5'] for r in cross_rows)}/{len(cross_rows)}"
            f" / top10 {sum(r['doc_hit_top10'] for r in cross_rows)}/{len(cross_rows)}"
            f" / top50 {sum(r['doc_hit_window'] for r in cross_rows)}/{len(cross_rows)}"
            "（生产 tutor 取 top_k=5，所以 top1/top5 才是实际送达 LLM 的）"
        )

    # ---- 5. 落盘 --------------------------------------------------------
    payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "db": args.db,
        "scope": getattr(SCOPE, "cache_key", "global"),
        "index_state": state,
        "thresholds_in_use": {
            **evidence.THRESHOLDS.as_dict(),
            "alpha": hybrid.ALPHA,
            "beta": hybrid.BETA,
        },
        "summary": {
            "inside_pass_rate": round(pass_rate, 4),
            "outside_refuse_rate": round(refuse_rate, 4),
            "colloquial_pass_rate": round(colloquial_rate, 4),
            "inside_accuracy": _accuracy(inside_rows),
            "formula_top1_trace_rate": round(
                sum(r["top1_formula_trace"] for r in formula_rows) / len(formula_rows), 4
            ),
            "formula_pass_rate": _pass_rate(formula_rows, None),
            "crosslingual_top1_rate": round(
                sum(r["doc_hit"] for r in cross_rows) / len(cross_rows), 4
            ),
            # 生产实际取的条数：tutor 用 top_k=5、resource 用 top_k=6。
            # top10/top50 只是"理论上能召回"，不等于进得了 LLM 上下文。
            "crosslingual_top5_rate": round(
                sum(r["doc_hit_top5"] for r in cross_rows) / len(cross_rows), 4
            ),
            "crosslingual_top10_rate": round(
                sum(r["doc_hit_top10"] for r in cross_rows) / len(cross_rows), 4
            ),
            "crosslingual_window_rate": round(
                sum(r["doc_hit_window"] for r in cross_rows) / len(cross_rows), 4
            ),
            "crosslingual_ranks": [r["doc_rank"] for r in cross_rows],
            "crosslingual_legacy_ranks": [r["legacy_doc_rank"] for r in cross_rows],
            # ---- 改前基线（纯 BM25 + 旧判据），同探针同口径 ----
            "legacy": {
                "inside_pass_rate": _pass_rate(inside_rows, "legacy"),
                "outside_refuse_rate": _refuse_rate(outside_rows, "legacy"),
                "colloquial_pass_rate": _pass_rate(colloquial_rows, "legacy"),
                "inside_exam_top1_rate": _exam_rate(inside_rows, "legacy"),
                "inside_chapter_hit_rate": round(
                    sum(r["legacy"]["top1_chapter_hit"] for r in inside_rows)
                    / len(inside_rows), 4
                ),
                "inside_must_hit_rate": round(
                    sum(r["legacy"]["top1_must_hit"] for r in inside_rows)
                    / len(inside_rows), 4
                ),
            },
            "inside_exam_top1_rate": _exam_rate(inside_rows, None),
        },
        "inside_probes": inside_rows,
        "colloqial_probes": colloquial_rows,
        "outside_probes": outside_rows,
        "formula_probes": formula_rows,
        "crosslingual_probes": cross_rows,
        "threshold_scan": grid,
        "fusion_scan": weight_grid if args.scan else [],
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n已写入 {out}")
    return 0


def _as_signals(row: dict):
    from app.services.knowledge.evidence import EvidenceSignals

    return EvidenceSignals(
        cosine_top1=row["cosine_top1"],
        cosine_top5=row["cosine_top5"],
        cosine_mean=row["cosine_mean"],
        cosine_std=row["cosine_std"],
        margin=row["margin"],
        z=row["z"],
        lex_coverage=row["lex_coverage"],
        lex_rare=row["lex_rare"],
        lex_bm25=row["lex_bm25"],
        unseen_share=row["unseen_share"],
        vector_used=True,
        global_unseen=row.get("global_unseen", row["unseen_share"]),
        cross_lingual=row.get("cross_lingual", False),
        seen_coverage=row.get("seen_coverage", 0.0),
    )


if __name__ == "__main__":
    raise SystemExit(main())
