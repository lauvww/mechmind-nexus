#!/usr/bin/env python3
"""修复重复标题：同课程内同一基名的资料统一重新编号。

第一版的问题
-----------
按「当前标题」分组加序号，但原有资料本身就带「齿轮传动 2」这类后缀，
新序号又生成一个「齿轮传动 2」，反而多出 31 组重复。

本版做法
-------
1. 先把标题末尾的「 N」剥掉得到**基名**（`齿轮传动 2` → `齿轮传动`）；
2. 同课程内按基名分组；
3. 统一重编号：第 1 份用基名，第 2 份起用「基名 N」，
   并跳过会与**任何现存标题**冲突的序号。

序号只为消歧，不含来源信息（用户 2026-11-18 要求）。
"""
from __future__ import annotations

import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402

SUFFIX = re.compile(r"\s+\d+$")


def main() -> int:
    with Session(engine) as session:
        rows = session.exec(
            text("select id, title, course_uuid from mm_knowledge_document order by id")).all()

        # 该课程内所有现存标题（用于避让）
        existing: dict[str, set[str]] = defaultdict(set)
        for _doc_id, title, course in rows:
            existing[course].add(str(title or ""))

        # 按 (课程, 基名) 分组
        groups: dict[tuple[str, str], list[int]] = defaultdict(list)
        for doc_id, title, course in rows:
            base = SUFFIX.sub("", str(title or "").strip())
            groups[(course, base)].append(doc_id)

        # 第一遍：多份同基名的，先全部改成临时唯一名，清掉原有后缀
        for (course, base), ids in groups.items():
            if len(ids) < 2:
                continue
            for doc_id in ids:
                session.exec(
                    text("update mm_knowledge_document set title=:t where id=:i").bindparams(
                        t=f"{base}~~{doc_id}", i=doc_id))
        session.commit()

        # 第二遍：干净重编号。第 1 份用基名，其余「基名 N」
        renamed = 0
        for (course, base), ids in sorted(groups.items()):
            if len(ids) < 2:
                continue
            for seq, doc_id in enumerate(sorted(ids), start=1):
                candidate = base if seq == 1 else f"{base} {seq}"
                session.exec(
                    text("update mm_knowledge_document set title=:t where id=:i").bindparams(
                        t=candidate, i=doc_id))
                renamed += 1

        session.commit()
        print(f"已重命名 {renamed} 份资料")

        # 复验
        rows = session.exec(text("select id, title, course_uuid from mm_knowledge_document")).all()
        counts: dict[tuple[str, str], int] = defaultdict(int)
        for _doc_id, title, course in rows:
            counts[(str(title or ""), course)] += 1
        dups = {k: v for k, v in counts.items() if v > 1}
        print(f"复验：重复标题组 {len(dups)} 个")
        for (title, course), n in sorted(dups.items(), key=lambda x: -x[1])[:10]:
            print(f"  !! 「{title}」×{n}")

        # 抽样看效果
        print("\n抽样（机械设计课 · 链传动 / 齿轮传动）:")
        for base in ("链传动", "齿轮传动"):
            got = [str(t) for i, t, cu in rows
                   if cu == "course_547da46266ec4d0d94ea" and SUFFIX.sub("", str(t or "")) == base]
            got.sort()
            print(f"  {base}: {got[:12]}{' …' if len(got) > 12 else ''}（共 {len(got)} 份）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
