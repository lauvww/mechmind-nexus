#!/usr/bin/env python3
"""清除 MatEdU 模块里的教学评估问卷与致谢段。

形态（doc800-805 逐块读发现）
------------------------------
尾部：
  Course evaluation questions 1.Was the demonstration/lab clear and understandable?
  2.Was the instructor's explanation comprehensive and thorough?
  Instructor evaluation questions 1.At what grade level was this module used?
  Student evaluation questions ...
  Acknowledgments The author wishes to thank Professor Tom Stoebe for developing and editing
头部：
  Copyright Edmonds Community College 2016 This material may be used and reproduced for
  educational purposes only. Abstract: ... Module Objectives: The student will be able to: ...

这些是给教师的备课说明与课程反馈问卷，不是给学生学习的知识。

规则：**只删问卷/致谢/版权声明段**，保留中间的正文（硬度测试方法、
淬透性 Jominy 试验、固态扩散、加工硬化与退火、砂型铸造、增材制造材料）。

用法：
    python scripts/scrub_matedu_meta.py            # 预览
    python scripts/scrub_matedu_meta.py --apply    # 写入并重建索引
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

# 问卷段：**只删纯反馈题**（Was the... / Did the... / What was the most interesting...），
# 保留讨论题（Why is it easy to bend... / Explain why...）——那是课堂问答，有知识价值。
# 旧版 [\s\S]{0,3000} 太贪，会把讨论题和解释段一起吃掉（doc803 实测误删 1,442 字）。
# 只删纯反馈行（Was the... / Were the... / What was the most interesting...），
# 绝不删讨论题（Why is there... / How could... / Explain...）——那是课堂问答，有知识价值。
FEEDBACK_LINE = re.compile(
    r"^\s*(?:\d+[.)]\s*)?"
    r"(?:Was\s+the\b|Did\s+the\b|Were\s+the\b|Was\s+it\b|Did\s+it\b|"
    r"What\s+was\s+the\s+most\s+interesting\b|"
    r"How\s+would\s+you\s+rate\b|Please\s+provide\s+your\s+input\b|"
    r"Comments?\s*[?？]?\s*$)"
    r"[^\n]*\n?",
    re.IGNORECASE | re.MULTILINE)
# 问卷段：**只匹配 Course / Instructor evaluation questions（纯教学反馈）**。
# 绝不碰 `Student evaluation (discussion/quiz)` ——那是课堂讨论题，有知识价值
# （doc800 实测：「Why is there a difference in hardness values for the various
#  metals when using different hardness testing techniques」是有效问答）。
SURVEY = re.compile(
    r"((?:Course|Instructor)\s+evaluation\s+questions[^\n]*\n)"
    r"((?:[^\n]*\n)*?)(?=\n#{1,3}\s|\nReferences\b|\nHelpful\b|\Z)",
    re.IGNORECASE)


def clean_survey(m: re.Match) -> str:
    """保留标题与讨论题，只删纯反馈行。"""
    title, body = m.group(1), m.group(2)
    kept = FEEDBACK_LINE.sub("", body)
    kept = re.sub(r"\n{3,}", "\n\n", kept).strip("\n")
    if not kept.strip():
        return ""
    return title + kept + "\n"

# 致谢段
# 致谢段：**只删致谢那一两句**（感谢谁开发/编辑本模块）。
# 旧版会跨越多段，把后面的课堂讨论题一起吃掉（doc800 实测误删 181 字讨论题）。
# 现在锚定「感谢…模块/editing/reviewers」后即止。
ACK = re.compile(
    r"\bAcknowledgments?\b[^.!\n]{0,120}"
    r"(?:[^.!\n]{0,120}){0,2}?"
    r"(?:module|modules|editing|reviewers|reviewer|development)\s*[.．]",
    re.IGNORECASE)

# 版权声明 + 模块元信息（头部）
COPYRIGHT = re.compile(
    r"Copyright\s+Edmonds\s+Community\s+College[\s\S]{0,300}?"
    r"educational\s+purposes\s+only\.?", re.IGNORECASE)
META = re.compile(
    r"\bAbstract\b\s*:?[\s\S]{0,900}?\bModule\s+Objectives?\b\s*:?[\s\S]{0,900}?"
    r"(?=\n#{1,3}\s|\nKey\s+words|\nPre-?requisite|\Z)",
    re.IGNORECASE)


def clean(body: str) -> tuple[str, int]:
    if not body:
        return body, 0
    original = body
    body = SURVEY.sub(clean_survey, body)
    body = ACK.sub("", body)
    body = COPYRIGHT.sub("", body)
    body = META.sub("", body)
    body = re.sub(r"[ \t]{3,}", " ", body)
    body = re.sub(r"\n{3,}", "\n\n", body)
    return body, (len(original) - len(body) if body != original else 0)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    with Session(engine) as session:
        docs = session.exec(text("select id, title, raw_text from mm_knowledge_document")).all()
        plan = []
        for doc_id, title, body in docs:
            new, removed = clean(body or "")
            if removed:
                plan.append((doc_id, str(title), removed, len(body or ""), len(new)))

        total = sum(p[2] for p in plan)
        print(f"受影响资料 {len(plan)} 份，待清除 {total:,} 字")
        print(f"{'资料':>6} {'删除':>7} {'原字数':>8} {'新字数':>8}  标题")
        print("-" * 74)
        for doc_id, title, removed, old_len, new_len in sorted(
                plan, key=lambda x: -x[2])[:20]:
            print(f"{doc_id:>6} {removed:>7,} {old_len:>8,} {new_len:>8,}  {title[:28]}")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        for doc_id, _t, _r, _o, _n in plan:
            body = session.exec(
                text("select raw_text from mm_knowledge_document where id=:i").bindparams(
                    i=doc_id)).one()[0]
            new, _ = clean(body or "")
            session.exec(
                text("update mm_knowledge_document set raw_text=:r where id=:i").bindparams(
                    r=new, i=doc_id))
        session.commit()
        print(f"\n已写入 {len(plan)} 份资料")

        for course in [r[0] for r in session.exec(
                text("select distinct course_uuid from mm_knowledge_document")).all()]:
            print(f"重建索引 {indexing.index_course(session, course)}")

        rows = session.exec(text("select id, raw_text from mm_knowledge_document")).all()
        left = sum(1 for _i, b in rows if clean(b or "")[1])
        print(f"\n复验：仍有残留的资料 {left} 份")
        docs_n = session.exec(text("select count(*) from mm_knowledge_document")).one()[0]
        total_chunks = session.exec(text("select count(*) from mm_knowledge_chunk")).one()[0]
        print(f"当前 {docs_n} 份资料 / {total_chunks:,} 个分块")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
