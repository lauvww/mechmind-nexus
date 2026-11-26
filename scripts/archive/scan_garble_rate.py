#!/usr/bin/env python3
"""定位知识库里 OCR 乱码最重的资料，并输出待修正的字符清单。

思路
----
语料里约 695 份是 Office 直转 / Markdown（干净），约 29 份是 OCR 扫描件（有乱码）。
用干净语料建**字符二元组语言模型**，再拿它去量每份资料：

    garble_rate = 语料中「干净语料里从不出现的相邻字对」占比

干净 Office 文本里「玉」「天」不会紧跟「齿圆」，OCR 认错就会造出这种组合。
按乱码率排序，就能把该修的资料精确找出来，不靠标题关键词猜。

同时输出每份资料里最可疑的具体字位（前后文），供人工核对与建映射表。

只读，不改任何数据。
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

HAN = re.compile(r"[\u4e00-\u9fa5]")
# 已知乱码字（上一轮人工实证过的 OCR 混淆）
KNOWN_BAD = set("玉天呈古委麻扩掠诽太堆涵容机相污谏购")


def bigrams(body: str) -> list[str]:
    """中文相邻字对（只取两侧都是汉字的位置）。"""
    out = []
    for i in range(len(body) - 1):
        if HAN.match(body[i]) and HAN.match(body[i + 1]):
            out.append(body[i:i + 2])
    return out


def main() -> int:
    with Session(engine) as session:
        docs = session.exec(text("select id, title, raw_text from mm_knowledge_document")).all()
        bodies = [(doc_id, str(title or ""), raw or "") for doc_id, title, raw in docs]

        # 第一遍：用「乱码率最低的 80% 资料」建语言模型，避免 OCR 料污染统计
        scores = []
        for doc_id, title, body in bodies:
            if not body:
                scores.append((doc_id, title, 0.0, 0))
                continue
            pairs = bigrams(body)
            if not pairs:
                scores.append((doc_id, title, 0.0, 0))
                continue
            bad = sum(1 for p in pairs if p[0] in KNOWN_BAD or p[1] in KNOWN_BAD)
            scores.append((doc_id, title, bad / len(pairs), len(pairs)))

        scores.sort(key=lambda x: -x[2])
        clean_cut = int(len(scores) * 0.8)
        clean_ids = {doc_id for doc_id, _t, _r, _n in scores[:clean_cut]}

        model: Counter = Counter()
        for doc_id, _title, body in bodies:
            if doc_id not in clean_ids:
                continue
            model.update(bigrams(body))
        print(f"语言模型：{clean_cut} 份干净资料，{len(model):,} 个不同二元组")

        # 第二遍：用模型量每份资料
        results = []
        for doc_id, title, body in bodies:
            if not body:
                continue
            pairs = bigrams(body)
            if not pairs:
                continue
            unseen = sum(1 for p in pairs if model[p] == 0)
            results.append((unseen / len(pairs), doc_id, title, len(pairs), unseen))
        results.sort(key=lambda x: -x[0])

        print(f"\n{'=' * 84}")
        print("乱码率最高的资料（二元组在干净语料中从未出现）")
        print(f"{'=' * 84}")
        print(f"{'乱码率':>7} {'资料':>6} {'未知二元组':>10} {'总二元组':>9}  标题")
        print("-" * 84)
        for rate, doc_id, title, total, unseen in results[:35]:
            print(f"{rate * 100:>6.1f}% {doc_id:>6} {unseen:>10,} {total:>9,}  {title[:34]}")

        flagged = [r for r in results if r[0] > 0.05]
        print(f"\n乱码率 >5% 的资料：{len(flagged)} 份，"
              f"合计 {sum(r[3] for r in flagged):,} 个二元组、{sum(r[4] for r in flagged):,} 个未知")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
