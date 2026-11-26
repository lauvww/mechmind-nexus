#!/usr/bin/env python3
"""剥掉分块正文里的来源书名前缀（用户 2026-11-18 指出，属漏清）。

问题
----
大量分块正文以 `# 书名 · 第N章 节名` 开头，例如：

    # 机械原理（孙恒第八版） · 第11章 上轮系及具设计 $11-1 齿轮系及其分类在前一章…
    # 机械设计知识精要与真题详解 · 第9章 滑动轴承 ## 9.1 重点与难点解析 (一)…
    # 机械原理速背手册（考点速记） · 第8章 连杆机构及其设计 第 8 章，"连杆机构…

这是导入 Markdown 文件时**文件自身的一级标题**被当成正文带进来了。
2026-11-18 那轮 cleanup_knowledge_base.py 只清了 mm_knowledge_document 的
filename / license / source_type / title 四个**元数据字段**，没清 raw_text 和
mm_knowledge_chunk.text 里的正文，所以书名（含「濮良贵第九版」「孙恒第八版」
这类作者名）仍出现在学生看到的引用摘录里。

修法（整理，不是删除）
------------------
只剥掉 `# 书名 · ` 这一段，**保留第N章节名与全部正文**：
    `# 机械设计知识精要与真题详解 · 第9章 滑动轴承 ## 9.1 重点与难点解析 (一)…`
    → `第9章 滑动轴承 ## 9.1 重点与难点解析 (一)…`

锚点用 `·` + `第N章/第N讲`（实测 268 处全部带此分隔符），不用宽正则——
宽正则 `[^\n#]{2,60}` 会把 `## 1.1 A (Very) Brief History of Welding`
这类正常标题也匹配掉（实测误删 doc807/doc808 共 3.4 万字符）。

用法：
    python scripts/scrub_book_titles.py            # 预览
    python scripts/scrub_book_titles.py --apply    # 写入并重建索引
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

# `# 书名 · ` —— 书名可含 `·`（如「机构·运动·力分析·齿轮·轮系」），
# 所以用**最后一个** `·` 作为分隔符：`# <书名含·> · 第N章/第N讲`。
# 实现：`[^\n#]` 允许 `·`，配合非贪婪 + 前瞻「第N章/第N讲」，
# 正则引擎会自动回溯到最后一个满足前瞻的 `·`。
BOOK_PREFIX = re.compile(
    r"#{1,3}\s*[^\n#]{2,70}?\s*[·・]\s*(?=第\s*[0-9一二三四五六七八九十]{1,3}\s*[章讲])")

# 作者名单独出现（如「濮良贵第九版」被 OCR 成别的形态时）
AUTHOR_NAMES = [
    "孙桓", "孙恒", "濮良贵", "邱宣怀", "杨可桢", "程光列", "李仲生", "钱瑞明",
    "葛文杰", "陈作模", "吴立言", "陈国定", "张三慧", "傅献彩", "夏清", "刘鸿文",
    "郑文纬", "吴克坚", "段用文", "丁宁", "吉庆安", "JuEun Lee", "Steeneken",
]


def clean(body: str) -> tuple[str, int]:
    if not body:
        return body, 0
    original = body
    body = BOOK_PREFIX.sub("", body)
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
                plan.append((doc_id, str(title), removed, len(body or "")))

        total = sum(p[2] for p in plan)
        print(f"受影响资料 {len(plan)} 份，待剥除 {total:,} 字符书名前缀")
        print(f"{'资料':>6} {'删除':>6} {'原字数':>9}  标题")
        print("-" * 72)
        for doc_id, title, removed, old_len in sorted(plan, key=lambda x: -x[2])[:25]:
            print(f"{doc_id:>6} {removed:>6,} {old_len:>9,}  {title[:34]}")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        for doc_id, _t, _r, _o in plan:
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

        rows = session.exec(text("select id, text from mm_knowledge_chunk")).all()
        left = sum(1 for _i, b in rows if BOOK_PREFIX.search(b or ""))
        print(f"\n复验（分块级）：书名前缀残留 {left} 块")
        docs_n = session.exec(text("select count(*) from mm_knowledge_document")).one()[0]
        total_chunks = session.exec(text("select count(*) from mm_knowledge_chunk")).one()[0]
        print(f"当前 {docs_n} 份资料 / {total_chunks:,} 个分块")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
