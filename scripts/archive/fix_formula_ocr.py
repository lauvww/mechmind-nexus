#!/usr/bin/env python3
"""用干净语料做上下文字符纠错：修复 OCR 公式乱码。

与 fix_ocr_errors.py 的区别
---------------------------
`fix_ocr_errors.py` 只在「同一份资料内」找上下文支撑，要求正确字在同资料
出现 ≥20 次——对**公式行稀疏分布**的长文档无能为力（doc417 有 28 万字符，
一个公式只出现一两次，同资料内永远凑不够 20 次）。

本脚本改用**全库干净语料**建模型：
- 语言模型只用「乱码率最低的 80% 资料」（Office 直转 + Markdown，约 579 份）；
- 对每个位置，看干净语料在**相同左右上下文**里主流是哪个字；
- 观测字不是主流、且主流占绝对优势（≥20 倍）时，判定为 OCR 认错。

因为正确文本的观测字本身就是主流，这个判据对干净资料零改动——
所以可以安全地对全库运行，只有真正认错的位置会被改。

判据
----
1. 同上下文：左右各 2 字完全相同；
2. 主流字在干净语料该上下文出现 ≥10 次；
3. 主流字 ≥ 观测字 ×20（在干净语料的该上下文里）；
4. 观测字在该上下文里出现 ≤2 次。

用法：
    python scripts/fix_formula_ocr.py            # 预览
    python scripts/fix_formula_ocr.py --apply    # 写入并重建索引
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
from app.services import indexing  # noqa: E402

CTX = 2
MIN_DOMINANT = 10      # 主流字在干净语料该上下文的最少出现次数
MIN_RATIO = 20         # 主流字至少是观测字的几倍
MAX_OBSERVED = 0       # 观测字在该上下文的最多出现次数

HAN = re.compile(r"[\u4e00-\u9fa5]")
KNOWN_BAD = set("玉天呈古委麻扩掠诽太堆污谏购")


def context_key(body: str, i: int) -> str | None:
    left = body[i - CTX:i] if i >= CTX else ""
    right = body[i + 1:i + 1 + CTX]
    if len(left) < CTX or len(right) < CTX:
        return None
    if not (HAN.match(left) and HAN.match(right)):
        return None
    return left + "\0" + right


def bigram_garble_rate(body: str) -> float:
    pairs = [body[i:i + 2] for i in range(len(body) - 1)
             if HAN.match(body[i]) and HAN.match(body[i + 1])]
    if not pairs:
        return 0.0
    bad = sum(1 for p in pairs if p[0] in KNOWN_BAD or p[1] in KNOWN_BAD)
    return bad / len(pairs)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    with Session(engine) as session:
        docs = session.exec(text("select id, title, raw_text from mm_knowledge_document")).all()
        bodies = [(doc_id, str(title or ""), raw or "") for doc_id, title, raw in docs]
        print(f"全库 {len(bodies)} 份资料")

        # ---------- 选干净语料 ----------
        scored = sorted(((bigram_garble_rate(b), doc_id, t, b) for doc_id, t, b in bodies),
                        key=lambda x: x[0])
        clean_cut = int(len(scored) * 0.8)
        clean = [x for x in scored[:clean_cut] if x[0] < 0.02]
        print(f"干净语料 {len(clean)} 份（乱码率 <2%）")

        # ---------- 建上下文 → 字符分布 ----------
        ctx_chars: dict[str, Counter] = defaultdict(Counter)
        for _rate, _doc_id, _title, body in clean:
            for i in range(CTX, len(body) - CTX):
                ch = body[i]
                if not HAN.match(ch):
                    continue
                key = context_key(body, i)
                if key:
                    ctx_chars[key][ch] += 1
        print(f"上下文样本 {len(ctx_chars):,} 个")

        # ---------- 在全库找该改的位置 ----------
        fixes: dict[tuple[str, str], tuple[str, int, int]] = {}
        titles = {doc_id: title for doc_id, title, _b in bodies}
        for doc_id, _title, body in bodies:
            for i in range(CTX, len(body) - CTX):
                ch = body[i]
                if not HAN.match(ch):
                    continue
                key = context_key(body, i)
                if not key:
                    continue
                counter = ctx_chars.get(key)
                if not counter or len(counter) < 2:
                    continue
                dominant, dom_count = counter.most_common(1)[0]
                if dominant == ch:
                    continue
                obs = counter.get(ch, 0)
                if dom_count < MIN_DOMINANT or obs > MAX_OBSERVED:
                    continue
                if dom_count < obs * MIN_RATIO:
                    continue
                fixes[(key, ch)] = (dominant, obs, dom_count)

        print(f"\n{'=' * 78}")
        print(f"确认的 OCR 认错（主流字 ≥{MIN_RATIO} 倍且 ≥{MIN_DOMINANT} 次）")
        print(f"{'=' * 78}")
        print(f"{'上下文':<14} {'错字':<4} {'应为':<4} {'错字数':>7} {'正字数':>7} {'倍数':>7}")
        print("-" * 78)
        for (key, wrong), (right, obs, dom) in sorted(fixes.items(), key=lambda x: -x[1][2])[:45]:
            left, right_ctx = key.split("\0")
            print(f"{left}【{wrong}】{right_ctx:<8} {wrong:<4} {right:<4} {obs:>7} {dom:>7} {dom / max(obs, 1):>6.0f}x")
        print(f"\n合计 {len(fixes):,} 组字符纠错")

        # ---------- 统计影响 ----------
        affected: dict[int, int] = {}
        total_fixed = 0
        for doc_id, _title, body in bodies:
            hits = 0
            for i in range(CTX, len(body) - CTX):
                ch = body[i]
                if not HAN.match(ch):
                    continue
                key = context_key(body, i)
                if key and (key, ch) in fixes:
                    hits += 1
            if hits:
                affected[doc_id] = hits
                total_fixed += hits
        print(f"将影响 {len(affected)} 份资料、改正 {total_fixed:,} 个字符")
        from collections import Counter as _C
        dist = _C()
        for _d, h in affected.items():
            if h == 1: dist["1 处"] += 1
            elif h <= 5: dist["2-5 处"] += 1
            elif h <= 20: dist["6-20 处"] += 1
            else: dist[">20 处"] += 1
        for k, v in dist.most_common(): print(f"    {k:8s} {v:>4} 份")
        print("  改动最多的资料：")
        for doc_id, hits in sorted(affected.items(), key=lambda x: -x[1])[:12]:
            print(f"    doc{doc_id:5d} {hits:>4} 处  {titles[doc_id][:34]}")

        # 抽验：打印改动前后的上下文
        print("\n=== 抽验（改动前后）===")
        shown = 0
        for doc_id, _title, body in bodies:
            if affected.get(doc_id, 0) < 3:
                continue
            for i in range(CTX, len(body) - CTX):
                ch = body[i]
                if not HAN.match(ch):
                    continue
                key = context_key(body, i)
                if key and (key, ch) in fixes:
                    right = fixes[(key, ch)][0]
                    print(f"  doc{doc_id} …{body[max(0,i-16):i]}[{ch}→{right}]{body[i+1:i+17]}…")
                    shown += 1
                    break
            if shown >= 12:
                break

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        # ---------- 执行 ----------
        total = 0
        for doc_id, _title, body in bodies:
            if not body:
                continue
            out = list(body)
            changed = 0
            for i in range(CTX, len(body) - CTX):
                ch = body[i]
                if not HAN.match(ch):
                    continue
                key = context_key(body, i)
                if key and (key, ch) in fixes:
                    out[i] = fixes[(key, ch)][0]
                    changed += 1
            if changed:
                session.exec(
                    text("update mm_knowledge_document set raw_text=:r where id=:i").bindparams(
                        r="".join(out), i=doc_id))
                total += changed
        session.commit()
        print(f"\n已改正 {total:,} 个字符，涉及 {len(affected)} 份资料")

        courses = [r[0] for r in session.exec(
            text("select distinct course_uuid from mm_knowledge_document")).all()]
        for course in courses:
            print(f"重建索引 {str(course)[:20]}：{indexing.index_course(session, course)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
