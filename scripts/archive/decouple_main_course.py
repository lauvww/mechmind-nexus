#!/usr/bin/env python3
"""把主课程「机械设计基础与制造工艺」解耦：资料迁走、跨课重复件删除。

三步
----
1. **删跨课重复件**：主课程里有 18 份资料与其他课程的资料正文完全相同
   （建 8 门新课时把那 6 本英文书复制了一份，没从主课程搬走）。
   重复正文合计 272.7 万字符，学生搜同一个问题会同时命中两条一模一样的引用。
   保留目标课程那份（课程归属更准确），删主课程这份。
2. **迁走剩余资料**：410 份中文考研资料按系列归机械原理/机械设计，
   6 份制造工艺英文书归机械制造工艺（这 6 份恰好在第 1 步已删），
   Gearing 与 Fastener Design Manual 两份独份英文书归机械设计。
3. **重建索引**：分块跟着资料走，最后重算受影响课程的 BM25 索引。

主课程本身（mm_course + 10 章 + 125 知识点）**不删**——它被 78 条已生成资源、
2 条学习路径、150 条 Agent 运行日志引用，删课程会让这些变成孤儿。
迁完之后主课程资料数为 0，是否连课程一起清理由用户决定。

用法：
    python scripts/decouple_main_course.py            # 预览
    python scripts/decouple_main_course.py --apply    # 执行
"""
from __future__ import annotations

import argparse
import hashlib
import json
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
from rebuild_kp_tree import (  # noqa: E402
    CHAPTER_KEYWORDS, DESIGN, EXACT_TOPICS, THEORY, resolve,
)

MAIN = "course_6989bd63d55a476b83d4"
MACHINING = "course_5ca265ea94b14b3ba2e1"

# 中文系列 → 目标课程
SERIES_TARGET: list[tuple[re.Pattern, str]] = [
    (re.compile(r"^机械设计"), DESIGN),
    (re.compile(r"^机械原理"), THEORY),
]

# 独份英文书 → 机械设计的具体章
ENGLISH_TO_DESIGN: dict[str, int] = {
    "Gearing": 10,                  # NASA Gearing → 第十章 齿轮传动
    "Fastener Design Manual": 5,    # NASA 紧固件设计手册 → 第五章 螺纹连接
}


def content_hash(raw: str) -> str:
    """正文哈希（忽略空白，避免换行差异造成误判）。"""
    return hashlib.sha256(re.sub(r"\s+", "", raw or "").encode()).hexdigest()


def route(title: str) -> tuple[str | None, int | None]:
    """决定一份主课程资料的去向；返回 (课程, 章号)，(None, None) = 无法判断。"""
    for key, chapter in ENGLISH_TO_DESIGN.items():
        if title.startswith(key):
            return DESIGN, chapter
    for pattern, course in SERIES_TARGET:
        if pattern.search(title):
            return course, None
    # 中文零散件（滑动轴承/链传动/蜗杆传动/连接设计课件…）按主题匹配
    for course in (DESIGN, THEORY):
        table = EXACT_TOPICS.get(course, {})
        for key in sorted(table, key=len, reverse=True):
            if key in title:
                return course, table[key]
        best, best_score = None, 0
        for number, words in CHAPTER_KEYWORDS[course].items():
            hit = sum(len(w) for w in words if w in title)
            if hit > best_score:
                best, best_score = number, hit
        if best_score >= 2:
            return course, best
    return None, None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    with Session(engine) as session:
        all_docs = session.exec(text("select id, course_uuid, title, raw_text from mm_knowledge_document")).all()
        main_docs = [(i, t, r) for i, c, t, r in all_docs if c == MAIN]

        # 全库按正文哈希分组，找出主课程里的重复件
        by_hash: dict[str, list[tuple[int, str, str]]] = defaultdict(list)
        for doc_id, course, title, raw in all_docs:
            by_hash[content_hash(raw)].append((doc_id, course, str(title or "")))
        duplicates = []
        for group in by_hash.values():
            if len(group) < 2:
                continue
            main_copies = [g for g in group if g[1] == MAIN]
            others = [g for g in group if g[1] != MAIN]
            if main_copies and others:
                duplicates.extend(main_copies)

        dup_ids = {d[0] for d in duplicates}
        dup_chars = sum(len(re.sub(r"\s+", "", next(r for i, c, t, r in all_docs if i == d[0]) or ""))
                        for d in duplicates)
        print(f"主课程 {len(main_docs)} 份资料")
        print(f"  ① 跨课重复件：{len(duplicates)} 份，正文合计 {dup_chars:,} 字符（删主课程这份，留目标课程那份）")

        # 剩余资料的去向
        trees = json.loads((ROOT / "data" / "kp_trees.json").read_text(encoding="utf-8"))
        plan = []
        for doc_id, title, raw in main_docs:
            if doc_id in dup_ids:
                continue
            target, chapter = route(str(title))
            if target is None:
                plan.append({"doc_id": doc_id, "title": str(title), "raw": raw,
                             "target": None, "resolved": None})
                continue
            item = {"doc_id": doc_id, "old_course": MAIN, "title": str(title), "raw": raw}
            resolved = resolve(item, trees, trust_chapter_number=False)
            if chapter is not None:
                resolved = {**resolved, "chapter": chapter, "how": f"独份英文书 → 第{chapter}章"}
            plan.append({"doc_id": doc_id, "title": str(title), "raw": raw,
                         "target": target, "resolved": resolved})

        counts = Counter("留在主课程" if p["target"] is None else p["target"] for p in plan)
        for target, count in counts.most_common():
            name = {"留在主课程": "留在主课程（无法判断归属）"}.get(target, {
                DESIGN: "→ 机械设计（濮良贵树）", THEORY: "→ 机械原理（孙恒树）",
                MACHINING: "→ 机械制造工艺"}.get(target, target))
            print(f"  ② {count:4d} 份  {name}")
        print(f"  合计迁走 {sum(counts.values())} 份")

        if any(p["target"] is None for p in plan):
            print("\n=== 无法判断归属的资料 ===")
            for p in plan:
                if p["target"] is None:
                    print(f"  doc{p['doc_id']:5d} {p['title'][:60]}")

        print("\n=== 删除的重复件（前 20）===")
        for doc_id, course, title in duplicates[:20]:
            print(f"  doc{doc_id:5d} 与 [{course[:10]}] 的 {title[:44]} 正文相同")
        if len(duplicates) > 20:
            print(f"  … 另 {len(duplicates) - 20} 份")

        print("\n=== 迁移动样例（前 10）===")
        for p in [x for x in plan if x["target"]][:10]:
            print(f"  doc{p['doc_id']:5d} {p['title'][:32]:34s} → {p['resolved']['how']}")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        # ---------- 执行 ----------
        root_kp, chapter_kp = {}, {}
        for course in (THEORY, DESIGN, MACHINING):
            row = session.exec(
                text("select id from mm_knowledge_point where course_uuid=:c and code='ROOT'").bindparams(
                    c=course)).one_or_none()
            if row:
                root_kp[course] = row[0]
            for r in session.exec(
                text("select code from mm_knowledge_point where course_uuid=:c and parent_code='ROOT'").bindparams(
                    c=course)).all():
                match = re.match(r"^[cy](\d+)$", r[0])
                if match:
                    chapter_kp[(course, int(match.group(1)))] = session.exec(
                        text("select id from mm_knowledge_point where course_uuid=:c and code=:k").bindparams(
                            c=course, k=r[0])).one()[0]

        # ① 删重复件（先删分块再删资料）
        for doc_id, _course, _title in duplicates:
            session.exec(text("delete from mm_knowledge_chunk where document_id=:i").bindparams(i=doc_id))
            session.exec(text("delete from mm_knowledge_document where id=:i").bindparams(i=doc_id))
        session.commit()
        print(f"\n已删除重复资料 {len(duplicates)} 份")

        # ② 迁资料
        moved = Counter()
        for p in plan:
            if p["target"] is None:
                continue
            resolved, target = p["resolved"], p["target"]
            kp_id = root_kp.get(target)
            if resolved.get("chapter") is not None:
                kp_id = chapter_kp.get((target, resolved["chapter"]), kp_id)
            session.exec(
                text("update mm_knowledge_document set course_uuid=:c, kp_id=:k where id=:i").bindparams(
                    c=target, k=kp_id, i=p["doc_id"]))
            session.exec(
                text("update mm_knowledge_chunk set course_uuid=:c, kp_id=:k where document_id=:i").bindparams(
                    c=target, k=kp_id, i=p["doc_id"]))
            moved[target] += 1
        session.commit()

        # ③ 重建索引
        for course in (THEORY, DESIGN, MACHINING):
            print(f"重建索引 {course[:14]}：{indexing.index_course(session, course)}")

        remaining = session.exec(
            text("select count(*) from mm_knowledge_document where course_uuid=:c").bindparams(c=MAIN)).one()[0]
        print(f"\n主课程剩余 {remaining} 份资料")
        for target, count in moved.items():
            name = {DESIGN: "机械设计", THEORY: "机械原理", MACHINING: "机械制造工艺"}.get(target, target)
            print(f"  迁入{name} {count} 份")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
