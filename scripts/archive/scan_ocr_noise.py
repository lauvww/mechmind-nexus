#!/usr/bin/env python3
"""扫描知识库里的 OCR 错字，输出可验证的变体映射。

方法（自验证，不靠猜）
----------------------
对每个目标术语 T（如「齿轮」）：
1. 在**同一份资料内**找与 T 等长、汉明距离 1–2 的字符串；
2. 只有「T 与候选变体在同资料内同时出现」才算候选——
   OCR 是把「齿轮」认成「元轮」，不会只认不错，所以正确形式必然也在；
3. 只有「T 的出现次数远大于变体」（默认 ≥5 倍）才判定为错字，
   避免把正常的同形词/异体词当错误。

为什么必须同资料比对：跨资料比对会把「轮系」和「轮轴」这类真正不同的词
算成变体。同资料内两者并存且一方占绝对多数，才是 OCR 错误的可靠信号。

只读，不改任何语料。
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402

TERMS = [
    # 机构与传动
    "齿轮", "齿根", "轮齿", "齿面", "齿廓", "啮合", "铰链", "凸轮", "曲柄", "摇杆",
    "连杆", "链轮", "蜗杆", "蜗轮", "联轴器", "离合器", "减速器", "棘轮", "槽轮",
    "间歇", "轮系", "行星", "传动", "带传动", "弹簧",
    # 连接与轴系
    "螺栓", "螺母", "螺纹", "螺钉", "花键", "键槽", "轴承", "滑动轴承", "滚动轴承",
    "轴系", "轴颈", "箱体", "机座",
    # 性能与力学
    "润滑", "磨损", "疲劳", "强度", "刚度", "应力", "应变", "扭矩", "转矩",
    "转速", "功率", "效率", "公差", "配合", "淬火", "回火", "退火", "正火",
    "渗碳", "屈服", "断裂", "点蚀", "胶合", "塑变",
    # 制造工艺
    "切削", "刀具", "铣削", "钻削", "磨削", "焊接", "铸造", "锻造", "热处理",
    "车削", "刨削", "拉削", "夹具", "基准", "工序",
]

# 只统计中文串，排除英文/数字/标点混入的候选
CHINESE = re.compile(r"^[\u4e00-\u9fa5]+$")


def hamming_within(a: str, b: str, limit: int) -> bool:
    """等长串的汉明距离是否 ≤ limit。"""
    if len(a) != len(b):
        return False
    diff = sum(1 for x, y in zip(a, b) if x != y)
    return 0 < diff <= limit


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=2, help="最大汉明距离")
    parser.add_argument("--ratio", type=float, default=5.0, help="正确形式至少是变体的几倍")
    args = parser.parse_args()

    with Session(engine) as session:
        docs = session.exec(text("select id, title, raw_text from mm_knowledge_document")).all()
        print(f"扫描 {len(docs)} 份资料…")

        # 变体 → {正确术语: Counter(资料id)}，以及每份资料内的计数
        variant_hits: dict[tuple[str, str], Counter] = defaultdict(Counter)
        term_doc_count: Counter = Counter()
        chunks_with_error = 0
        error_total = 0
        doc_error: set[int] = set()

        for doc_id, _title, raw in docs:
            text_body = raw or ""
            if not text_body:
                continue
            # 每份资料内：术语出现次数 + 等长候选串次数
            local_terms: Counter = Counter()
            for term in TERMS:
                n = text_body.count(term)
                if n:
                    local_terms[term] = n
                    term_doc_count[term] += 1
            if not local_terms:
                continue

            # 收集资料内所有中文 n-gram（按目标术语长度）
            lengths = {len(t) for t in local_terms}
            grams: dict[int, Counter] = {n: Counter() for n in lengths}
            for n in lengths:
                counter = grams[n]
                for i in range(len(text_body) - n + 1):
                    piece = text_body[i:i + n]
                    if CHINESE.match(piece):
                        counter[piece] += 1

            for term, term_count in local_terms.items():
                n = len(term)
                for candidate, cand_count in grams[n].items():
                    if candidate == term or cand_count >= term_count:
                        continue
                    if hamming_within(term, candidate, args.limit):
                        variant_hits[(term, candidate)][doc_id] += cand_count
                        error_total += cand_count
                        doc_error.add(doc_id)

        # 判定：正确形式在资料内至少是变体的 ratio 倍
        confirmed: list[tuple[str, str, int, int, int]] = []
        for (term, candidate), per_doc in variant_hits.items():
            # 重新按资料核验倍数
            ok_docs = 0
            total_var = 0
            for doc_id, var_count in per_doc.items():
                raw = next((r for i, _t, r in docs if i == doc_id), "") or ""
                term_count = raw.count(term)
                if term_count >= var_count * args.ratio:
                    ok_docs += 1
                    total_var += var_count
            if ok_docs >= 1 and total_var >= 3:
                confirmed.append((term, candidate, total_var, ok_docs, len(per_doc)))

        confirmed.sort(key=lambda x: -x[2])
        print(f"\n{'=' * 78}")
        print(f"确认的 OCR 变体（正确形式 ≥ 变体 ×{args.ratio:g}，同资料内）")
        print(f"{'=' * 78}")
        print(f"{'正确术语':<10} {'错字变体':<10} {'出现次数':>8} {'涉及资料':>8} {'错误率':>8}")
        print("-" * 78)
        for term, candidate, total_var, ok_docs, _docs in confirmed:
            term_total = sum((next((r for i, _t, r in docs if i == d), "") or "").count(term)
                             for d in per_doc_lookup(variant_hits, term, candidate))
            rate = total_var / (total_var + term_total) * 100 if (total_var + term_total) else 0
            print(f"{term:<10} {candidate:<10} {total_var:>8} {ok_docs:>8} {rate:>7.1f}%")

        print(f"\n合计 {len(confirmed)} 组变体，错字出现 {sum(c[2] for c in confirmed):,} 次，"
              f"涉及 {len(doc_error)} 份资料")
        return 0


def per_doc_lookup(variant_hits, term, candidate):
    return variant_hits[(term, candidate)]


if __name__ == "__main__":
    raise SystemExit(main())
