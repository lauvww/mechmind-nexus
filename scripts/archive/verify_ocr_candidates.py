#!/usr/bin/env python3
"""验证自动发现的 OCR 乱码，用干净语料二元组判定正确形式。

为什么需要这一步
------------
`fix_word_ocr.py` 的自动发现只按「汉明距离 1」取第一个匹配，猜得不准：
    「两极件直接接触而极成的可动连接」→ 猜「极限」，实际应是「构成」
    「由亍极件间具有两个相对运动自由度」→ 猜「由度」，实际应是「由于」

本脚本对每个候选乱码串，用**干净语料的二元组统计**判定该改哪个字：
- 若把第 1 字改成 x 后 `x+第二字` 在干净语料高频出现 → 改第 1 字；
- 若把第 2 字改成 y 后 `第一字+y` 高频出现 → 改第 2 字；
- 两者都成立时取二元组频次更高的那个。

同时输出该乱码串的全部上下文样例，供人工确认。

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

HAN = re.compile(r"[\u4e00-\u9fa5]")
OCR_HINT = re.compile(r"真题|详解|辅导|指南|精要|典型题|强化|冲刺|串讲|模拟|考点|背诵|简答")


def bigrams(body: str) -> list[str]:
    return [body[i:i + 2] for i in range(len(body) - 1)
            if HAN.match(body[i]) and HAN.match(body[i + 1])]


def hamming1(a: str, b: str) -> bool:
    return len(a) == len(b) and sum(1 for x, y in zip(a, b) if x != y) == 1


def main() -> int:
    with Session(engine) as session:
        docs = session.exec(text("select id, title, raw_text from mm_knowledge_document")).all()
        bodies = [(doc_id, str(title or ""), raw or "") for doc_id, title, raw in docs]
        ocr_ids = {doc_id for doc_id, title, _b in bodies if OCR_HINT.search(title)}

        clean_freq: Counter = Counter()
        ocr_freq: Counter = Counter()
        for doc_id, _title, body in bodies:
            target = ocr_freq if doc_id in ocr_ids else clean_freq
            target.update(bigrams(body))

        ocr_only = [(w, c) for w, c in ocr_freq.items() if clean_freq[w] == 0 and c >= 3]
        common_terms = [w for w, c in clean_freq.most_common(4000) if c >= 30]

        # 候选：与高频术语差一字
        candidates: dict[str, list[str]] = {}
        for wrong, count in ocr_only:
            for term in common_terms:
                if hamming1(wrong, term):
                    candidates.setdefault(wrong, []).append(term)

        print(f"候选乱码串 {len(candidates)} 个（只在 OCR 料出现、干净语料完全没有）")
        print()
        print(f"{'乱码':<6} {'判定':<6} {'依据':<14} {'次数':>5} {'备选术语':<16}")
        print("-" * 92)

        verdicts = []
        for wrong, terms in sorted(candidates.items(), key=lambda x: -ocr_freq[x[0]]):
            count = ocr_freq[wrong]
            # 用干净语料二元组判定该改哪个字
            best = None
            for term in terms:
                for pos in (0, 1):
                    if wrong[pos] == term[pos]:
                        continue
                    new_pair = term[:2]  # 替换后的完整二字串
                    freq = clean_freq[new_pair]
                    # 还要看与前后文的衔接：取该乱码在原文中的左右邻字
                    if freq >= 20 and (best is None or freq > best[2]):
                        best = (term, pos, freq)
            if best is None:
                continue
            term, pos, freq = best
            which = "第1字" if pos == 0 else "第2字"
            verdicts.append((wrong, term, pos, count, freq))
            print(f"{wrong:<6} {term:<6} {which}+频{freq:<6} {count:>5} {','.join(terms[:5]):<16}")

        print(f"\n可用二元组判定 {len(verdicts)} 个，合计 {sum(v[3] for v in verdicts):,} 处")

        # 输出每个的前 3 种上下文
        print(f"\n{'=' * 92}")
        print("上下文抽验（前 25 个）")
        print(f"{'=' * 92}")
        for wrong, term, pos, count, _freq in verdicts[:25]:
            ctxs: Counter = Counter()
            for doc_id, _t, body in bodies:
                if doc_id not in ocr_ids:
                    continue
                for m in re.finditer(re.escape(wrong), body):
                    ctxs[body[max(0, m.start() - 16):m.end() + 16].replace("\n", " ")] += 1
            print(f"\n【{wrong}】→ {term}（改{'第1字' if pos == 0 else '第2字'}，{count} 次）")
            for c, n in ctxs.most_common(3):
                print(f"    ×{n} …{c[:66]}…")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
