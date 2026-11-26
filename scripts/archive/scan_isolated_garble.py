#!/usr/bin/env python3
"""逐份过 OCR 料：找出所有剩余孤立乱码并给出纠正建议。

思路
----
前三轮修掉的是「有规律的系统性混淆」（凾→分、极→构、摩氛→摩擦…）。
剩下的孤立乱码（磊氛、磨措、机居堆作）没有规律，但有一个共同特征：
**这些字在干净语料里极少或从不出现，却在 OCR 料里成批出现**。

所以逐字扫：对 OCR 料里每个高频字，看它在干净语料的出现次数。
次数为 0 或极低的，就是 OCR 造字——再用干净语料的二元组上下文
推断它该是什么字，输出建议供确认。

这一步是「人工逐段读」的系统化替代：不靠人眼翻 93 万字符，
而是让干净语料自己指出每个可疑位置该是什么。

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


def main() -> int:
    with Session(engine) as session:
        docs = session.exec(text("select id, title, raw_text from mm_knowledge_document")).all()
        bodies = [(doc_id, str(title or ""), raw or "") for doc_id, title, raw in docs]
        ocr = [(i, t, b) for i, t, b in bodies if OCR_HINT.search(t)]
        clean = [(i, t, b) for i, t, b in bodies if not OCR_HINT.search(t)]
        print(f"OCR 料 {len(ocr)} 份 / {sum(len(b) for _i, _t, b in ocr):,} 字符")
        print(f"干净料 {len(clean)} 份 / {sum(len(b) for _i, _t, b in clean):,} 字符")

        clean_char: Counter = Counter()
        clean_bigram: Counter = Counter()
        for _i, _t, b in clean:
            for ch in b:
                if HAN.match(ch):
                    clean_char[ch] += 1
            for k in range(len(b) - 1):
                if HAN.match(b[k]) and HAN.match(b[k + 1]):
                    clean_bigram[b[k:k + 2]] += 1

        ocr_char: Counter = Counter()
        for _i, _t, b in ocr:
            for ch in b:
                if HAN.match(ch):
                    ocr_char[ch] += 1

        # 可疑字：OCR 料里出现 ≥3 次，干净语料里 ≤1 次
        suspects = [(ch, ocr_char[ch], clean_char[ch]) for ch in ocr_char
                    if ocr_char[ch] >= 3 and clean_char[ch] <= 1]
        suspects.sort(key=lambda x: -x[1])
        print(f"\n可疑字 {len(suspects)} 个（OCR ≥3 次、干净料 ≤1 次）")

        # 对每个可疑字，用二元组上下文推断该是什么
        print(f"\n{'=' * 96}")
        print("逐字判定（用干净语料二元组推断正确字）")
        print(f"{'=' * 96}")
        print(f"{'乱码字':<5} {'OCR':>4} {'干净':>4} {'建议':<5} {'依据':<10} {'样例上下文'}")
        print("-" * 96)

        suggestions: dict[str, str] = {}
        for ch, ocr_n, clean_n in suspects:
            # 收集该字在 OCR 料里的左右邻字
            lefts: Counter = Counter()
            rights: Counter = Counter()
            samples: list[str] = []
            for _i, _t, b in ocr:
                for m in re.finditer(re.escape(ch), b):
                    pos = m.start()
                    if pos > 0 and HAN.match(b[pos - 1]):
                        lefts[b[pos - 1]] += 1
                    if pos + 1 < len(b) and HAN.match(b[pos + 1]):
                        rights[b[pos + 1]] += 1
                    if len(samples) < 3:
                        samples.append(b[max(0, pos - 14):pos + 15].replace("\n", " "))
            if not lefts and not rights:
                continue

            # 候选：让 (左, X) 和 (X, 右) 都在干净语料里高频出现的字
            best, best_score = None, 0
            for cand in clean_char:
                if clean_char[cand] < 50:
                    continue
                score = 0
                for left, n in lefts.most_common(6):
                    score += clean_bigram[left + cand] * n
                for right, n in rights.most_common(6):
                    score += clean_bigram[cand + right] * n
                if score > best_score:
                    best, best_score = cand, score
            if best is None:
                continue
            # 只有当原字的二元组得分明显更低时才建议
            orig_score = 0
            for left, n in lefts.most_common(6):
                orig_score += clean_bigram[left + ch] * n
            for right, n in rights.most_common(6):
                orig_score += clean_bigram[ch + right] * n
            if best_score <= orig_score * 2:
                continue
            suggestions[ch] = best
            sample = samples[0] if samples else ""
            print(f"{ch:<5} {ocr_n:>4} {clean_n:>4} {best:<5} {best_score:>10}  …{sample[:52]}…")

        print(f"\n建议替换 {len(suggestions)} 个字：")
        for ch, right in sorted(suggestions.items(), key=lambda x: -ocr_char[x[0]]):
            print(f"  {ch} → {right}  （OCR {ocr_char[ch]} 次 / 干净 {clean_char[ch]} 次）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
