#!/usr/bin/env python3
"""系统清除书籍前置部分（用户 2026-11-18 指出：没读全部书）。

三类漏清（此前只做了定向关键词扫描，没逐本读）
-------------------------------------------
1. **书名前缀（无章号形态）**：`# 机械设计与机械原理考研指南（上册） · 平面机构的结构分析`
   ——上一轮 scrub_book_titles.py 只匹配 `· 第N章`，这种 `· <章节名>`（无章号）
   形态漏了 268 处里的相当一部分。

2. **整段书籍前言**：版权页 + 内容提要 + 第一/二/三版前言 + 致谢 + 目录。
   实测 doc2488「平面机构的结构分析」8,239 字里 **5,300 字（64%）是前言**：
   封面信息、主编名（彭文生/杨家军/王均荣）、ISBN、策划编辑、考研人数统计
   （"2013 年研究生入学考试的人数达 180 万"）、党的十八大报告摘录、致谢段
   （"刘瞬寿教授为本书提供了部分研究生入学模拟试题,在此深表谢意!"）。
   真知识从「第一篇 机械设计 第1章 机械设计总论 ## 1.1 主要内容与基本要求」开始。

3. **目录段**：`目 录(上册)第一篇 机械设计 ## 2.3 例题精选与解析.33)…`

判据
----
**前言区间** = [文档开头, 第一个真知识标记之前]，且区间内必须含 ≥1 个前言特征词。
真知识标记（按可靠性排序）：
  - `## 1.1.1 主要内容` / `## 1.1 主要内容与基本要求`（考研指南系列的标准起点）
  - 第一个长度 > 150 字的连续中文段落（且不含 `##`）

用法：
    python scripts/scrub_book_preface.py            # 预览
    python scripts/scrub_book_preface.py --apply    # 写入并重建索引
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

# ① 书名前缀（无章号也匹配）：`# 书名 · 章节名`
BOOK_PREFIX = re.compile(
    r"#{1,3}\s*[^\n#]{2,70}?\s*[·・]\s*"
    r"(?=(?:第\s*[0-9一二三四五六七八九十]{1,3}\s*[章讲])"
    r"|(?:[\u4e00-\u9fa5]{2,12}(?:的|及其|与|和)?[\u4e00-\u9fa5]{0,10}\s*(?:##|$|\n)))")

# ② 前言特征词（出现 ≥1 个即认定是前言区）
PREFACE_MARKERS = [
    "内容提要", "策划编辑", "责任校对", "责任监印", "ISBN",
    "担任主编", "编著者", "21世纪高等学校", "本书第一版",
    "本书既可作为", "参加此次修订", "参加本书编撰", "全国在读研究生",
    "全国招收研究生", "在此深表谢意", "批评指正", "莘莘学子",
    "硕士研究生入学考试科目", "自主招生录取", "考研热", "科教兴国战略",
    "前言", "目 录", "目录(",
]

# ③ 真知识起点标记
KNOWLEDGE_START = [
    re.compile(r"##\s*1[.]1(?:[.]1)?\s*(?:主要内容|重点)"),
    re.compile(r"第[一二三]篇\s*[\u4e00-\u9fa5]{2,8}\s*第\s*[0-9一二三四五六七八九十]{1,3}\s*章"),
]


def find_knowledge_start(body: str) -> int | None:
    """找真知识起点。

    注意：不能要求标记后 80 字内无 `##`——标记本身就是 `## 1.1`。
    改为要求标记后 400 字内有**连续中文正文**（>120 字无 ## 打断），
    以此排除目录里的 `## 2.3 例题精选与解析.33)` 这类条目。
    """
    best = None
    for pat in KNOWLEDGE_START:
        for m in pat.finditer(body):
            tail = body[m.start():m.start() + 500]
            # 找最长的一段无 ## 连续中文
            run = 0
            for seg in re.split(r"#{1,3}\s", tail):
                run = max(run, len(seg))
            if run >= 120:
                best = m.start() if best is None else max(best, m.start())
    return best


def clean(body: str) -> tuple[str, int, str]:
    """返回 (新文本, 删除字数, 说明)。"""
    if not body:
        return body, 0, ""
    original_len = len(body)
    notes = []

    # ① 书名前缀
    new = BOOK_PREFIX.sub("", body)
    if new != body:
        notes.append(f"书名前缀 {len(body) - len(new)} 字符")
        body = new

    # ② 前言区
    start = find_knowledge_start(body)
    if start and start > 200:
        head = body[:start]
        hits = [m for m in PREFACE_MARKERS if m in head]
        if hits:
            body = body[start:]
            notes.append(f"前言区 {start:,} 字符（命中 {len(hits)} 个特征词）")

    body = re.sub(r"[ \t]{3,}", " ", body)
    body = re.sub(r"\n{3,}", "\n\n", body)
    return body, original_len - len(body), "；".join(notes)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    with Session(engine) as session:
        docs = session.exec(text("select id, title, raw_text from mm_knowledge_document")).all()
        plan = []
        for doc_id, title, body in docs:
            new, removed, note = clean(body or "")
            if removed:
                plan.append((doc_id, str(title), removed, len(body or ""), note))

        total = sum(p[2] for p in plan)
        print(f"受影响资料 {len(plan)} 份，待清除 {total:,} 字符")
        print(f"{'资料':>6} {'删除':>7} {'原字数':>8} {'占比':>5}  说明")
        print("-" * 92)
        for doc_id, title, removed, old_len, note in sorted(
                plan, key=lambda x: -x[2])[:30]:
            print(f"{doc_id:>6} {removed:>7,} {old_len:>8,} {removed/old_len*100:>4.0f}%  "
                  f"{title[:24]:<26} {note[:28]}")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        for doc_id, _t, _r, _o, _n in plan:
            body = session.exec(
                text("select raw_text from mm_knowledge_document where id=:i").bindparams(
                    i=doc_id)).one()[0]
            new, _removed, _note = clean(body or "")
            session.exec(
                text("update mm_knowledge_document set raw_text=:r where id=:i").bindparams(
                    r=new, i=doc_id))
        session.commit()
        print(f"\n已写入 {len(plan)} 份资料")

        for course in [r[0] for r in session.exec(
                text("select distinct course_uuid from mm_knowledge_document")).all()]:
            print(f"重建索引 {indexing.index_course(session, course)}")

        # 复验
        rows = session.exec(text("select id, raw_text from mm_knowledge_document")).all()
        left_prefix = sum(1 for _i, b in rows if BOOK_PREFIX.search(b or ""))
        left_pref = sum(1 for _i, b in rows
                        if (st := find_knowledge_start(b or "")) and st > 200
                        and any(m in (b or "")[:st] for m in PREFACE_MARKERS))
        print(f"\n复验：书名前缀残留 {left_prefix} 份、前言区残留 {left_pref} 份")
        docs_n = session.exec(text("select count(*) from mm_knowledge_document")).one()[0]
        total_chunks = session.exec(text("select count(*) from mm_knowledge_chunk")).one()[0]
        print(f"当前 {docs_n} 份资料 / {total_chunks:,} 个分块")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
