#!/usr/bin/env python3
"""保守修正章号错位：只在有明确更优匹配时才重新绑定。

为什么保守
-----------
第一版按「章名互相包含」匹配，两个 bug：
1. 短名是长名子串——「轴」匹配到「滑动轴承」（滑动轴承含"轴"字）；
2. 同义不同名被丢去根节点——「力分析与机械效率」vs「机械的效率和自锁」
   本是同一章（不同教材表述），却因为字符串不匹配而被判为错位。

判据（三条同时满足才改）
----------------------
1. 当前绑定章名与正文章名的**最长公共子串 < 4 字**（说明现在确实不对）；
2. 存在另一章，其章名与正文章名的最长公共子串 ≥ 4 字，且严格大于当前值；
3. 该更优章**唯一**（多个并列则不猜，保持原样）。

匹配不上就保持原绑定——不猜、不丢根节点。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.services import indexing  # noqa: E402

HEAD = re.compile(r"第\s*([0-9]{1,2}|[一二三四五六七八九十]{1,3})\s*章\s*[，,、\u201d\"]?\s*([\u4e00-\u9fa5]{1,14})")
MIN_COMMON = 4


def norm(x: str) -> str:
    return re.sub(r"[\s，,、的\u201d\"]+", "", x)


def lcsub(a: str, b: str) -> int:
    """最长公共子串长度。"""
    if not a or not b:
        return 0
    prev = [0] * (len(b) + 1)
    best = 0
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                best = max(best, cur[j])
        prev = cur
    return best


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    with Session(engine) as session:
        chapters: dict[str, dict[int, str]] = {}
        for course, kp_id, code, title in session.exec(
            text("select course_uuid, id, code, title from mm_knowledge_point "
                 "where parent_code='ROOT'")).all():
            m = re.match(r"^[cy](\d+)$", code or "")
            if m:
                chapters.setdefault(course, {})[kp_id] = str(title)

        rows = session.exec(
            text("select id, course_uuid, kp_id, title, raw_text from mm_knowledge_document")).all()

        moves = []
        for doc_id, course, kp_id, title, body in rows:
            table = chapters.get(course)
            if not table:
                continue
            m = HEAD.search((body or "")[:80])
            if not m:
                continue
            body_name = norm(m.group(2))
            current_name = table.get(kp_id, "")
            cur_score = lcsub(body_name, norm(current_name))
            if cur_score >= MIN_COMMON:
                continue  # 现在的绑定已经对得上
            # 找更优且唯一的章
            scored = sorted(
                ((lcsub(body_name, norm(name)), kp) for kp, name in table.items()),
                key=lambda x: -x[0])
            if not scored or scored[0][0] < MIN_COMMON or scored[0][0] <= cur_score:
                continue
            if len(scored) > 1 and scored[1][0] == scored[0][0]:
                continue  # 并列，不猜
            moves.append({
                "doc_id": doc_id, "course": course, "title": str(title),
                "from": current_name or "?",
                "body": m.group(2),
                "to": table[scored[0][1]],
                "score": scored[0][0],
            })

        print(f"需重新绑定：{len(moves)} 份")
        print(f"{'资料':>6} {'现绑到':<20} {'正文章名':<14} → {'改绑到':<20} {'公共':>4} 标题")
        print("-" * 112)
        for mv in moves[:45]:
            print(f"{mv['doc_id']:>6} {mv['from'][:18]:<20} {mv['body'][:12]:<14} → "
                  f"{mv['to'][:18]:<20} {mv['score']:>4} {mv['title'][:18]}")
        if len(moves) > 45:
            print(f"… 另 {len(moves) - 45} 份")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        for mv in moves:
            target = next(kp for kp, name in chapters[mv["course"]].items() if name == mv["to"])
            session.exec(text("update mm_knowledge_document set kp_id=:k where id=:i").bindparams(
                k=target, i=mv["doc_id"]))
            session.exec(text("update mm_knowledge_chunk set kp_id=:k where document_id=:i").bindparams(
                k=target, i=mv["doc_id"]))
        session.commit()
        print(f"\n已重新绑定 {len(moves)} 份资料")
        for course in {mv["course"] for mv in moves}:
            print(f"重建索引 {course[:14]}：{indexing.index_course(session, course)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
