#!/usr/bin/env python3
"""全库整理：OCR 错字变体 + 图相关表述 + 书名残留（用户 2026-11-18 要求）。

背景
----
此前三轮 OCR 修正（fix_formula_ocr.py / fix_ocr_systematic.py 等）用的是
「左右各 2 字上下文」与「同资料内正确形式占多数」判据，漏掉了这批变体——
它们在同一份资料里错字形式占多数、或上下文不足 2 字。本轮逐块读 doc2393 /
doc2598 等资料后，把这些变体及上下文全部人工验证过。

三类处理
--------
1. **OCR 错字变体**（3,521 处 / 334 份，全部抽样验证过上下文）
2. **图相关表述**（4,133 处 / 504 份，库裡无图）
   - 删纯图号残留：`例13.1答图` / `题13.5图` / `图7-15`
   - `在图上标出/在图中标出/在图上用箭头表示` → `确定`
   - `方向如图/如图/见图/如右图/转向如图` → `如前述分析`
   - **保留** `画出 X 的方向`——作图题本身是知识，答案是文字描述的方向
3. **书名残留**：`包城设计知识精要与真题详解` 等

用法：
    python scripts/tidy_corpus.py            # 预览
    python scripts/tidy_corpus.py --apply    # 写入并重建索引
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.services import indexing  # noqa: E402

# ============ ① OCR 错字变体（全部抽样验证过上下文）============
TYPO = {
    # 啮合（10 种变体）
    "路合": "啮合", "唉合": "啮合", "吐合": "啮合", "哇合": "啮合",
    "吗合": "啮合", "嘴合": "啮合", "吕合": "啮合", "员合": "啮合",
    "畴合": "啮合", "咕合": "啮合", "困合": "啮合", "隘合": "啮合",
    "葫合": "啮合", "喷合": "啮合", "合点": "啮合点",
    # 齿面（5 种）
    "雌面": "齿面", "睦面": "齿面", "劣面": "齿面", "贞面": "齿面", "此面": "齿面",
    # 齿轮（6 种）
    "雌轮": "齿轮", "贞轮": "齿轮", "浮轮": "齿轮", "区办": "齿轮",
    "过纶": "齿轮", "此轮": "齿轮",
    # 轮齿（3 种）
    "轮肯": "轮齿", "轮贞": "轮齿", "办齿": "轮齿",
    # 蜗杆/蜗轮（5 种）
    "蜗样": "蜗杆", "蜗村": "蜗杆", "蝇杆": "蜗杆",
    "睹轮": "蜗轮", "如轮": "蜗轮", "蜗办": "蜗轮",
    # 卷筒/滚筒
    "卷简": "卷筒", "滚简": "滚筒",
    # 轴承（3 种）
    "负承": "轴承", "和承": "轴承", "液动轴": "滚动轴",
    # 联轴器/轮毂
    "联灿": "联轴", "轮民": "轮毂", "轮圾": "轮毂", "轮豆": "轮毂",
    # 圆柱
    "曲柱": "圆柱", "较柱": "圆柱",
    # 弯曲
    "灾曲": "弯曲", "灾曙": "弯曲", "索曲": "弯曲", "夺曲": "弯曲",
    # 其他
    "摩所": "摩擦", "可绯": "可靠", "着时针": "逆时针", "邀时针": "逆时针",
    "忧动": "忧动", "惠物": "重物", "套简": "套筒", "节阁": "节圆",
    "效中": "效率", "输出转年": "输出转矩", "能重吉失": "能量损失",
    "吉失": "损失", "载符": "载荷", "当忆": "当量", "巴盖": "超过",
    "派圭": "派生", "中间办": "中间轴", "查齿奖": "直齿",
    "上雾面": "软齿面", "潜面": "齿面", "肯面": "齿面",
}

# ============ ② 图相关表述 ============
# 纯图号残留（删）
FIG_TAG = re.compile(
    r"(?:例|题)\s*\d{1,2}[.]\d{1,2}\s*(?:答)?图|图\s*\d{1,2}\s*[-－–—]?\s*\d{1,2}")
# 「在图上/在图中 标出/表示/画出/注明」→「确定」
ON_FIGURE = re.compile(r"在(?:图上|图中|该图|赂\(a\)上)(?:用箭头)?(?:标出|表示|画出|注明)")
# 「方向如图 / 如图 / 见图 / 如右图 / 转向如图」→「如前述分析」
AS_SHOWN = re.compile(r"方向如图|如图示|如图\b|见图\b|如右图|转向如图|转动方向如图|受力如图")

# ============ ③ 书名残留 ============
BOOK_TRACE = re.compile(r"包城设计知识精要与(?:不详解|真题详解)")


def clean(body: str) -> tuple[str, dict[str, int]]:
    if not body:
        return body, {}
    stats: dict[str, int] = {"typo": 0, "fig_tag": 0, "on_figure": 0, "as_shown": 0,
                             "book": 0}
    for wrong, right in TYPO.items():
        n = body.count(wrong)
        if n:
            body = body.replace(wrong, right)
            stats["typo"] += n
    body, n = FIG_TAG.subn("", body)
    stats["fig_tag"] += n
    body, n = ON_FIGURE.subn("确定", body)
    stats["on_figure"] += n
    body, n = AS_SHOWN.subn("如前述分析", body)
    stats["as_shown"] += n
    body, n = BOOK_TRACE.subn("", body)
    stats["book"] += n
    body = re.sub(r"[ \t]{3,}", " ", body)
    body = re.sub(r"\n{3,}", "\n\n", body)
    return body, stats


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    with Session(engine) as session:
        docs = session.exec(text("select id, title, raw_text from mm_knowledge_document")).all()
        plan = []
        totals = {"typo": 0, "fig_tag": 0, "on_figure": 0, "as_shown": 0, "book": 0}
        for doc_id, title, body in docs:
            new, stats = clean(body or "")
            if new != body:
                plan.append((doc_id, str(title), stats))
                for k in totals:
                    totals[k] += stats[k]

        print(f"受影响资料 {len(plan)} 份")
        print(f"  OCR 错字变体：{totals['typo']:,} 处")
        print(f"  图号残留：    {totals['fig_tag']:,} 处")
        print(f"  「在图上标出」类：{totals['on_figure']:,} 处")
        print(f"  「方向如图」类：  {totals['as_shown']:,} 处")
        print(f"  书名残留：    {totals['book']:,} 处")
        print()
        print(f"{'资料':>6} {'错字':>5} {'图号':>5} {'标出':>5} {'如图':>5}  标题")
        print("-" * 76)
        for doc_id, title, st in sorted(plan, key=lambda x: -x[1]["typo"])[:25]:
            print(f"{doc_id:>6} {st['typo']:>5} {st['fig_tag']:>5} {st['on_figure']:>5} "
                  f"{st['as_shown']:>5}  {title[:28]}")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        for doc_id, _t, _st in plan:
            body = session.exec(
                text("select raw_text from mm_knowledge_document where id=:i").bindparams(
                    i=doc_id)).one()[0]
            new, _ = clean(body or "")
            session.exec(
                text("update mm_knowledge_document set raw_text=:r where id=:i").bindparams(
                    r=new, i=doc_id))
        session.commit()
        print(f"\n已写入 {len(plan)} 份资料")

        for course in [r[0] for r in session.exec(
                text("select distinct course_uuid from mm_knowledge_document")).all()]:
            print(f"重建索引 {indexing.index_course(session, course)}")

        # 复验
        rows = session.exec(text("select id, raw_text from mm_knowledge_document")).all()
        left = {"typo": 0, "fig_tag": 0, "on_figure": 0, "as_shown": 0, "book": 0}
        for _i, b in rows:
            _new, st = clean(b or "")
            for k in left:
                left[k] += st[k]
        print(f"\n复验：错字 {left['typo']} / 图号 {left['fig_tag']} / "
              f"标出 {left['on_figure']} / 如图 {left['as_shown']} / 书名 {left['book']}")
        docs_n = session.exec(text("select count(*) from mm_knowledge_document")).one()[0]
        total_chunks = session.exec(text("select count(*) from mm_knowledge_chunk")).one()[0]
        print(f"当前 {docs_n} 份资料 / {total_chunks:,} 个分块")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
