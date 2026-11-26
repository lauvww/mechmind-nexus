#!/usr/bin/env python3
"""修复 OCR 料里的多字乱码形式，并发现漏网的系统性乱码。

为什么只修多字形式
----------------
单字替换（天→σ、玉→σ）实测不可行：OCR 把 σ、点标签 K/A、"题"等混成了
同一个汉字，同一个字在不同位置是不同东西——
    「渐开线上任一点 天 处的法线」 天 应是点标签
    「多以客观呈式出现」           呈 应是「题」
    「齿厚也增加 2 玉」             玉 才是 σ
所以单字映射会引入新错误。多字形式（摩氛、习链、齿而…）语义唯一，替换安全。

流程
----
1. **已确认表**：逐条核过全部上下文后人工确认的映射（见 WORD_FIXES），直接替换；
2. **自动发现**：找「只出现在 OCR 料里、干净语料中完全没有」的二字串，
   再检查它与某个高频干净术语是否只差一个字（汉明距离 1）——命中即为
   漏网的系统性乱码，列出来供人工核对后加入 WORD_FIXES。

用法：
    python scripts/fix_word_ocr.py            # 预览
    python scripts/fix_word_ocr.py --apply    # 写入并重建索引
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.services import indexing  # noqa: E402

# 逐条核过全部上下文后确认的映射（顺序无关，长的先替换由代码保证）
WORD_FIXES: dict[str, str] = {
    # 摩擦（OCR 把「摩擦」认成多种形式，全部上下文已核）
    "摩氛": "摩擦", "摩掠": "摩擦", "摩扩": "摩擦", "麻擦": "摩擦",
    "诽擦": "摩擦", "大擦": "摩擦", "购乔氛": "构成摩擦",
    # 机构 / 机械 / 零件
    "机相堆件": "机械零件", "相堆件": "零件", "机本": "机械", "机相": "机构",
    "涵容": "涵盖",
    # 挠性转子 / 挠性联轴器
    "挑性": "挠性", "描性": "挠性",
    # 齿面（齿而粗糙度 / 齿而点蚀 / 齿而采用）
    "齿而": "齿面",
    # 分度圆（与节圆对照那段）
    "分度圈": "分度圆",
    # 屈服极限
    "正绾大服": "屈服极限",
    # 表面
    "表贞": "表面",
    # 匀缓转动
    "匀谴": "匀缓",
    # A 点（轨迹作图那段）
    "召 点": "A 点",
    # 复合铰链 / 固定铰链
    "习链": "铰链",
}

# 疑似 OCR 料的标题特征（用于自动发现阶段缩小范围）
OCR_HINT = re.compile(r"真题|详解|辅导|指南|精要|典型题|强化|冲刺|串讲|模拟|考点|背诵|简答")
HAN = re.compile(r"[\u4e00-\u9fa5]")


def bigrams(body: str) -> list[str]:
    return [body[i:i + 2] for i in range(len(body) - 1)
            if HAN.match(body[i]) and HAN.match(body[i + 1])]


def hamming1(a: str, b: str) -> bool:
    return len(a) == len(b) and sum(1 for x, y in zip(a, b) if x != y) == 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    with Session(engine) as session:
        docs = session.exec(text("select id, title, raw_text from mm_knowledge_document")).all()
        bodies = [(doc_id, str(title or ""), raw or "") for doc_id, title, raw in docs]
        print(f"全库 {len(bodies)} 份资料")

        ocr_ids = {doc_id for doc_id, title, _b in bodies if OCR_HINT.search(title)}
        print(f"疑似 OCR 料 {len(ocr_ids)} 份")

        # ---------- 1. 统计已确认映射的影响 ----------
        print(f"\n{'=' * 76}")
        print("① 已确认的多字乱码映射")
        print(f"{'=' * 76}")
        print(f"{'乱码':<8} {'应为':<8} {'次数':>6} {'资料':>5}")
        print("-" * 76)
        total_hits = 0
        affected: dict[int, int] = {}
        for wrong, right in sorted(WORD_FIXES.items(), key=lambda x: -len(x[0])):
            count = 0
            docs_hit = 0
            for doc_id, _title, body in bodies:
                n = body.count(wrong)
                if n:
                    count += n
                    docs_hit += 1
                    affected[doc_id] = affected.get(doc_id, 0) + n
            if count:
                print(f"{wrong:<8} {right:<8} {count:>6} {docs_hit:>5}")
                total_hits += count
        print(f"\n合计 {total_hits:,} 处，涉及 {len(affected)} 份资料")

        # ---------- 2. 自动发现漏网的系统性乱码 ----------
        clean_freq: Counter = Counter()
        ocr_freq: Counter = Counter()
        for doc_id, _title, body in bodies:
            target = ocr_freq if doc_id in ocr_ids else clean_freq
            target.update(bigrams(body))

        # 干净语料里的高频术语（备选正确形式）
        common_terms = [w for w, c in clean_freq.most_common(3000) if c >= 30]
        # 只在 OCR 料出现、干净语料完全没有的二字串
        ocr_only = [(w, c) for w, c in ocr_freq.items() if clean_freq[w] == 0 and c >= 3]
        discoveries = []
        for wrong, count in ocr_only:
            for term in common_terms:
                if hamming1(wrong, term):
                    discoveries.append((wrong, term, count))
                    break
        discoveries.sort(key=lambda x: -x[2])

        print(f"\n{'=' * 76}")
        print("② 自动发现：只出现在 OCR 料、与高频术语只差一字的二字串")
        print(f"{'=' * 76}")
        print(f"{'乱码':<8} {'疑为':<8} {'次数':>6}  样例上下文")
        print("-" * 76)
        for wrong, term, count in discoveries[:40]:
            doc_id, _t, body = next((d for d in bodies if wrong in d[2]), (None, None, ""))
            pos = body.find(wrong)
            ctx = body[max(0, pos - 14):pos + 16].replace("\n", " ") if pos >= 0 else ""
            print(f"{wrong:<8} {term:<8} {count:>6}  …{ctx[:52]}…")
        print(f"\n发现 {len(discoveries)} 组（未自动应用，需人工核对后加入 WORD_FIXES）")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        # ---------- 执行 ----------
        total = 0
        for doc_id, _title, body in bodies:
            if not body:
                continue
            new = body
            for wrong, right in sorted(WORD_FIXES.items(), key=lambda x: -len(x[0])):
                if wrong in new:
                    total += new.count(wrong)
                    new = new.replace(wrong, right)
            if new != body:
                session.exec(
                    text("update mm_knowledge_document set raw_text=:r where id=:i").bindparams(
                        r=new, i=doc_id))
        session.commit()
        print(f"\n已替换 {total:,} 处")

        courses = [r[0] for r in session.exec(
            text("select distinct course_uuid from mm_knowledge_document")).all()]
        for course in courses:
            print(f"重建索引 {str(course)[:20]}：{indexing.index_course(session, course)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
