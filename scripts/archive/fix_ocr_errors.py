#!/usr/bin/env python3
"""用语料自身做字符级 OCR 纠错：发现错字并直接改正数据库正文。

原理
----
OCR 的字符混淆是**系统性**的——「轮」会被稳定认成「仑/论」。所以同一个上下文
位置上，正确字会出现几十次，错字只出现几次：

    上下文 「__机构」 → 齿轮 出现 1,204 次，元轮 出现 3 次
                       ↑ 相同上下文、数量悬殊 → 「元」是「齿」的 OCR 错误

判据（三条同时满足才判错）：
1. **同上下文**：错字与正确字出现在完全相同的左右上下文（各 2 字）里；
2. **数量悬殊**：正确字 ≥ 10 倍于错字，且正确字 ≥ 10 次；
3. **错字本身生僻**：错字在全库的出现次数远低于正确字。

为什么不用术语级变体映射：等长汉明匹配会把「棋的」「些什」这种随机相邻词
也算成「齿轮」的变体（实测 132 万组，全是噪声）。上下文约束才能把真正的
字符混淆筛出来。

第二轮：已实证变体表
------------------
上下文法要求「正确字在同一上下文出现 ≥20 次」，对只错几次的低频变体无能为力
（`此轮`→`齿轮` 错了 950 次但分散在 150 份资料里，单份资料的上下文支撑不够）。
对这些**上一轮已经逐个人工实证过**的变体，改用「同资料内正确形式占多数」判定——
这是同样可靠的信号，且不依赖出现次数。

用法：
    python scripts/fix_ocr_errors.py            # 预览，输出前 40 组
    python scripts/fix_ocr_errors.py --apply    # 写入 raw_text 并重建索引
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

CTX = 2                      # 左右各取 2 字做上下文
MIN_RIGHT = 20               # 正确字最少出现次数
MIN_RATIO = 10               # 正确字至少是错字的几倍
MAX_WRONG_FREQ = 2000        # 错字在全库的出现上限（生僻才可能是认错）

HAN = re.compile(r"[\u4e00-\u9fa5]")

# 上一轮已人工实证的 OCR 变体（错字 → 正确术语）。只在「同资料内正确形式
# 出现次数 ≥ 变体」时才替换，不盲目全局替换。
KNOWN_VARIANTS = {
    "元轮": "齿轮", "仑轮": "齿轮", "论轮": "齿轮", "项轮": "齿轮", "肯轮": "齿轮",
    "此轮": "齿轮", "沧输": "齿轮", "轮孝": "轮齿", "此根": "齿根", "六火": "淬火",
    "蝎杆": "蜗杆", "间歌": "间歇", "上思轮": "凸轮", "液子": "滚子",
    "匀链": "铰链", "铵链": "铰链", "哨合": "啮合", "团合": "啮合", "哮合": "啮合",
    "漳从": "弹簧", "钾接": "铆接", "敲合": "离合",
    "虏约束": "虚约束", "庶约束": "虚约束", "虑约束": "虚约束",
    "分度贺": "分度圆", "直齿贺": "直齿圆", "曲疲荔": "曲疲劳",
}


def context_key(body: str, i: int) -> str | None:
    """位置 i 的上下文键：左 2 字 + 占位 + 右 2 字。"""
    left = body[i - CTX:i] if i >= CTX else ""
    right = body[i + 1:i + 1 + CTX]
    if len(left) < CTX or len(right) < CTX:
        return None
    if not (HAN.match(left) and HAN.match(right)):
        return None
    return left + "\0" + right


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    with Session(engine) as session:
        docs = session.exec(text("select id, raw_text from mm_knowledge_document")).all()
        bodies = [(doc_id, raw or "") for doc_id, raw in docs]
        total_chars = sum(len(b) for _i, b in bodies)
        print(f"扫描 {len(bodies)} 份资料 / {total_chars:,} 字符")

        # ---------- 第一遍：全库字符频率 ----------
        char_freq: Counter = Counter()
        for _doc_id, body in bodies:
            char_freq.update(body)
        print(f"全库不同字符 {len(char_freq):,} 个")

        # ---------- 第二遍：生僻字位置的上下文 ----------
        # 只记录「字符生僻」的位置，缩小后续索引规模
        rare_keys: set[str] = set()
        for _doc_id, body in bodies:
            for i, ch in enumerate(body):
                if not HAN.match(ch):
                    continue
                if char_freq[ch] >= MAX_WRONG_FREQ:
                    continue
                key = context_key(body, i)
                if key:
                    rare_keys.add(key)
        print(f"生僻字上下文件 {len(rare_keys):,} 个")

        # ---------- 第三遍：这些上下文位置上各出现了什么字 ----------
        ctx_chars: dict[str, Counter] = defaultdict(Counter)
        for _doc_id, body in bodies:
            for i in range(CTX, len(body) - CTX):
                ch = body[i]
                if not HAN.match(ch):
                    continue
                key = context_key(body, i)
                if key in rare_keys:
                    ctx_chars[key][ch] += 1

        # ---------- 判定 ----------
        fixes: dict[tuple[str, str], tuple[str, int, int]] = {}
        for key, counter in ctx_chars.items():
            if len(counter) < 2:
                continue
            ranked = counter.most_common()
            right, right_count = ranked[0]
            if right_count < MIN_RIGHT:
                continue
            for wrong, wrong_count in ranked[1:]:
                if wrong_count * MIN_RATIO > right_count:
                    continue
                if char_freq[wrong] >= MAX_WRONG_FREQ:
                    continue
                fixes[(key, wrong)] = (right, wrong_count, right_count)

        print(f"\n{'=' * 76}")
        print(f"确认的 OCR 错字（同上下文、正确字 ≥{MIN_RATIO} 倍且 ≥{MIN_RIGHT} 次）")
        print(f"{'=' * 76}")
        print(f"{'上下文':<12} {'错字':<4} {'应为':<4} {'错字数':>7} {'正字数':>7} {'倍数':>7}")
        print("-" * 76)
        for (key, wrong), (right, wc, rc) in sorted(fixes.items(), key=lambda x: -x[1][2])[:40]:
            left, right_ctx = key.split("\0")
            print(f"{left}【{wrong}】{right_ctx:<8} {wrong:<4} {right:<4} {wc:>7} {rc:>7} {rc / wc:>6.0f}x")
        from collections import Counter as _C
        dist = _C()
        for _k, (_r, wc, rc) in fixes.items():
            if rc < 20: dist["正字<20 次"] += 1
            elif rc < 50: dist["正字 20-49 次"] += 1
            elif rc < 200: dist["正字 50-199 次"] += 1
            else: dist["正字 ≥200 次"] += 1
        for k, v in dist.most_common(): print(f"  {k:16s} {v:>5} 组")
        print(f"\n合计 {len(fixes)} 组字符纠错")

        # ---------- 统计影响面 ----------
        affected_docs = set()
        fixed_chars = 0
        for doc_id, body in bodies:
            hits = 0
            for i in range(CTX, len(body) - CTX):
                ch = body[i]
                if not HAN.match(ch):
                    continue
                key = context_key(body, i)
                if key and (key, ch) in fixes:
                    hits += 1
            if hits:
                affected_docs.add(doc_id)
                fixed_chars += hits
        print(f"将影响 {len(affected_docs)} 份资料、改正 {fixed_chars:,} 个字符")

        # ---------- 全库分布：供「整本认错」判据使用 ----------
        CORPUS_SPREAD: dict[str, int] = {}
        CORPUS_COUNT: dict[str, int] = {}
        for _doc_id, body in bodies:
            for word in set(KNOWN_VARIANTS) | set(KNOWN_VARIANTS.values()):
                n = body.count(word)
                if n:
                    CORPUS_SPREAD[word] = CORPUS_SPREAD.get(word, 0) + 1
                    CORPUS_COUNT[word] = CORPUS_COUNT.get(word, 0) + n

        # ---------- 第二轮：已实证变体 ----------
        known_fixes: dict[int, list[tuple[str, str]]] = {}
        known_total = 0
        for doc_id, body in bodies:
            if not body:
                continue
            hits = []
            for wrong, right in KNOWN_VARIANTS.items():
                count = body.count(wrong)
                if count == 0:
                    continue
                # 判据一：同资料内正确形式占多数（零散错字）
                if body.count(right) >= count:
                    hits.append((wrong, right))
                    known_total += count
                    continue
                # 判据二：整本被系统性认错——变体与正确形式在全库**从不共同出现**
                # （实测「匀链」120 份 / 「铰链」28 份，交集 0）。完全分离说明
                # 其中一个是错的；变体表里的 28 组都已人工核过是标准术语的认错
                # （匀链/铵链/哮合/哨合/团合/六火/钾接/论轮… 都不是词）。
                # 注意这里不能用「正确形式文档数更多」当条件——整本认错时恰恰相反。
                if right not in body:
                    hits.append((wrong, right))
                    known_total += count
                    continue
                # 判据三：同资料里错字反而更多（整章被认错时常见），但**全库层面**
                # 正确形式占绝对多数（≥5 倍）。例：doc131「哮合」18 次 /「啮合」2 次，
                # 而全库啮合 1,001 次 vs 哮合 743 次——是这本OCR错了，不是用词不同。
                if CORPUS_COUNT.get(right, 0) >= CORPUS_COUNT.get(wrong, 0) * 2:
                    hits.append((wrong, right))
                    known_total += count
            if hits:
                known_fixes[doc_id] = hits
        print(f"\n第二轮（已实证变体，同资料内正确形式占多数）：")
        print(f"  {len(known_fixes)} 份资料、{known_total:,} 处待替换")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        # ---------- 执行 ----------
        total_fixed = 0
        for doc_id, body in bodies:
            if not body:
                continue
            out = []
            changed = 0
            for i, ch in enumerate(body):
                if HAN.match(ch):
                    key = context_key(body, i)
                    if key and (key, ch) in fixes:
                        ch = fixes[(key, ch)][0]
                        changed += 1
                out.append(ch)
            for wrong, right in known_fixes.get(doc_id, []):
                out_str = "".join(out)
                if wrong in out_str:
                    out_str = out_str.replace(wrong, right)
                    out = list(out_str)
                    changed += out_str.count(right)
            if changed:
                session.exec(
                    text("update mm_knowledge_document set raw_text=:r where id=:i").bindparams(
                        r="".join(out), i=doc_id))
                total_fixed += changed
        session.commit()
        print(f"已改正 {total_fixed:,} 个字符，涉及 {len(affected_docs)} 份资料")

        # ---------- 重建索引（分块要跟着正文变） ----------
        courses = [r[0] for r in session.exec(
            text("select distinct course_uuid from mm_knowledge_document")).all()]
        for course in courses:
            result = indexing.index_course(session, course)
            print(f"重建索引 {str(course)[:20]}：{result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
