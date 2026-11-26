#!/usr/bin/env python3
"""按「错字密度」量化全库垃圾分块。

判据
----
主信号是**已实证的 OCR 错字**出现密度（每百字几处），不是术语密度：
- chunk1091948（用户点出的那段）：382 字里 18 处错字 = 4.7 处/百字；
- 同资料的可用的块：如 1091955「计算公陈: R=37-(2P+D)」只有 1 处（公陈→公式）。

术语密度不能单独用——垃圾块里也会碰巧含「机构」「齿轮」等常见词
（chunk1091948 有 9 个术语，但全是错字上下文）。

阈值（用 doc2516 实测标定）：
    err_per_100 >= 1.5  → 垃圾（该资料实测：可用块 ≤0.6，垃圾块 ≥2.1）
    err_per_100 >= 3.0  → 严重垃圾（整段不可读）

输出按资料聚合 + 样例，供确认后删除。
只读，不改数据。
"""
from __future__ import annotations

import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402

# 已实证的 OCR 错字（错字 → 正确）。只取能确认变体的，不用单字希腊字母
ERR_PATTERNS = [
    # 整词认错
    "儿科", "册合", "证确", "解笃", "自镇", "机醋", "俏题", "精齐", "从轮", "汪章",
    "仿距", "深子", "等速转玫", "闭针", "网恰", "吉庆安", "专试吧",
    "合题规律", "昌考", "炽操", "主讲", "融业课", "参考资斜", "吴克坚",
    # 常见的单字/双字认错（在机械语境下几乎必错）
    "公陈", "运动副叻", "目由虔", "目由度", "机司", "天量", "未燥", "万向",
    "财陈", "财链", "向化图形", "屯面机构", "纯滩动", "交操瓯", "侈件",
    "渐听线", "外嗜合", "推力机", "大全的室内", "运动锋征", "全知人",
    "左石", "分信略", "规律馆沪", "挫源", "回国醒国", "委置",
    "有确定机醋运动", "近面机", "大和干个", "目接接触",
]

ERR_LIMIT = 1.5      # 处/百字，超过即判垃圾
ERR_SEVERE = 3.0     # 处/百字，超过即判严重垃圾
MIN_LEN = 60         # 分块最短长度


def main() -> int:
    with Session(engine) as session:
        chunks = session.exec(text("select id, document_id, text from mm_knowledge_chunk")).all()
        docs = session.exec(text("select id, title from mm_knowledge_document")).all()
        titles = {d[0]: str(d[1] or "") for d in docs}

        bad, severe = [], []
        for chunk_id, doc_id, body in chunks:
            body = body or ""
            if len(body) < MIN_LEN:
                continue
            hits = sum(body.count(w) for w in ERR_PATTERNS)
            if hits == 0:
                continue
            per100 = hits / len(body) * 100
            if per100 >= ERR_SEVERE:
                severe.append((chunk_id, doc_id, per100, hits, len(body), body))
            elif per100 >= ERR_LIMIT:
                bad.append((chunk_id, doc_id, per100, hits, len(body), body))

        print(f"{'=' * 96}")
        print(f"垃圾分块：{len(bad) + len(severe)} / {len(chunks)}"
              f"（{(len(bad)+len(severe))/len(chunks)*100:.1f}%）"
              f"  其中严重 {len(severe)}")
        print(f"{'=' * 96}")

        by_doc: Counter = Counter()
        for chunk_id, doc_id, *_ in bad + severe:
            by_doc[doc_id] += 1
        print(f"\n涉及 {len(by_doc)} 份资料：")
        print(f"{'资料':>6} {'垃圾块':>6} {'总块':>6} {'占比':>6}  标题")
        print("-" * 96)
        for doc_id, count in by_doc.most_common(40):
            total = session.exec(
                text("select count(*) from mm_knowledge_chunk where document_id=:d").bindparams(
                    d=doc_id)).one()[0]
            print(f"{doc_id:>6} {count:>6} {total:>6} {count/total*100:>5.0f}%  {titles.get(doc_id,'?')[:36]}")

        print(f"\n{'=' * 96}")
        print("严重垃圾样例（前 8）")
        print(f"{'=' * 96}")
        for chunk_id, doc_id, per100, hits, length, body in severe[:8]:
            print(f"\nchunk{chunk_id} doc{doc_id} {per100:.1f}处/百字 ({hits}处/{length}字)")
            print(f"  {body[:190]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
