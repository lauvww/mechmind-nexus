#!/usr/bin/env python3
"""扫描跨章资料：一份资料里含多个章节标记的，就是需要按知识结构切分的。

章节标记形态（语料里实际出现的）：
    第10章 / 第十章 / 第 10 章 / 第10 章
    第5讲 / 第 5 讲
    10-2（节级，形如 `## 10-2 齿轮传动的失效形式`）

输出每份资料的章节序列，用于判断该切几段、每段归哪。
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

CN = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
      "十一": 11, "十二": 12, "十三": 13, "十四": 14, "十五": 15, "十六": 16, "十七": 17, "十八": 18}

# 章标记：第N章 / 第N讲（N 可为中文或阿拉伯数字）
CHAPTER = re.compile(r"第\s*([0-9]{1,2}|[一二三四五六七八九十]{1,3})\s*[章讲]")
# 节标记：## 10-2 或 $10-2
SECTION = re.compile(r"(?:^|\n)\s*(?:#{1,4}\s*|[$§]\s*)([0-9]{1,2})\s*-\s*([0-9]{1,2})\s+([^\n]{2,30})")


def to_num(raw: str) -> int | None:
    if raw in CN:
        return CN[raw]
    try:
        return int(raw)
    except ValueError:
        return None


def main() -> int:
    with Session(engine) as session:
        rows = session.exec(
            text("select id, course_uuid, title, raw_text from mm_knowledge_document")).all()
        print(f"全库 {len(rows)} 份资料")
        multi = []
        for doc_id, course, title, body in rows:
            body = body or ""
            seq = []
            for m in CHAPTER.finditer(body):
                n = to_num(m.group(1))
                if n:
                    seq.append((n, "讲" if "讲" in m.group(0) else "章"))
            # 去重（连续同章只留一次）
            dedup = []
            for n, kind in seq:
                if not dedup or dedup[-1][0] != n:
                    dedup.append((n, kind))
            if len(dedup) >= 2:
                multi.append((doc_id, str(title), course, dedup, len(body)))

        print(f"含多个章节标记的资料：{len(multi)} 份")
        print()
        print(f"{'doc':>6} {'章数':>4} {'字符':>9}  章节序列  标题")
        print("-" * 110)
        for doc_id, title, course, seq, length in sorted(multi, key=lambda x: -len(x[3])):
            kinds = "".join(f"{n}{k}" for n, k in seq[:14])
            if len(seq) > 14:
                kinds += "…"
            print(f"{doc_id:>6} {len(seq):>4} {length:>9,}  {kinds:44s} {title[:34]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
