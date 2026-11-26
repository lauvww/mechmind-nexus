#!/usr/bin/env python3
"""清除知识库正文里的第三方来源痕迹。

已实证的痕迹（逐块读 doc2516–2524 时发现）
----------------------------------------
- 作者名：吉庆安 / 吉庆区 / 吉庆纪 / 吉庆托 / 郑文纬 / 吴克坚 / 丁宁 / 主讲
- 机构名：专试吧 / 老试吧 / 专业课辅导 / 815（院校专业课代号）
- 书籍页眉：「机械原理命题规律分析与常考知识点精讲」「机醋原理 合题规律分析」
- 教材署名行：「机械学学科组，郑惫文伟、吴克坚主编」

规则（与 AGENTS.md「知识库纯净度」一致）
-----------------------------------
- 机构名/作者名：**只删名字本身，保留句子其余内容**——不整行删，
  否则会把「根据常用运动副和机构的效率我们就可以计算出一部机器的效率」
  这种正常知识句一起删掉。
- 院校代号「815」：**只删「815 机X原理」这种页眉组合**。绝不做全局 815 正则——
  doc808 里有 `815-399-8700`（美国焊接学会电话）、doc2411 里有 `8$815-3`（题号），
  全局替换会误删合法数字。
- 页眉整行：整行都是页眉时才删整行。

用法：
    python scripts/scrub_source_traces.py            # 预览
    python scripts/scrub_source_traces.py --apply    # 写入并重建索引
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

# 作者名 / 机构名 / 主讲人：只删名字，保留句子
NAMES = [
    "吉庆安", "吉庆区", "吉庆纪", "吉庆托", "郑惫文伟", "郑文纬", "吴克坚", "丁宁",
    "专试吧", "老试吧", "专试皮", "专试安", "专业课辅导",
]

# 整段页眉模式（匹配整段删除）
HEADERS = [
    re.compile(r"[#\s]*机械原理命题规律分析与常考知识点精讲[^\n]{0,40}"),
    # 变体：无书名号/前缀、单独出现的「命题规律分析及常考知识点精讲」
    re.compile(r"《?命题规律分析\s*及\s*常考知识点精讲》?"),
    re.compile(r"命题规律分析\s*及常考知识点精讲"),
    re.compile(r"模拟预测卷\s*[一二三四五六]?\s*命题规律分析"),
    re.compile(r"注意事项策略精\s*i\s*间"),
    re.compile(r"[#\s]*机[醋司]原理\s*合题规律分析[^\n]{0,30}"),
    re.compile(r"[#\s]*放?俏题规律分析及常考知识点精讲"),
    re.compile(r"815\s*机[醋司优]原理"),
    re.compile(r"机械学学科组[^\n]{0,30}主编"),
    re.compile(r"主讲\s*[=＝]?\s*丁宁"),
    re.compile(r"专题[一二三四五六七八九十百]+\s*[\u4e00-\u9fa5、]{2,20}\s*815"),
]


def scrub(body: str) -> tuple[str, int]:
    """返回 (清洗后文本, 删除处数)。"""
    if not body:
        return body, 0
    original = body
    hits = 0

    # 1) 整段页眉
    for pattern in HEADERS:
        body, n = pattern.subn("", body)
        hits += n

    # 2) 机构名 / 作者名：只删名字本身
    for name in NAMES:
        n = body.count(name)
        if n:
            body = body.replace(name, "")
            hits += n

    # 4) 清理连续空白（不并行：保留原有换行结构）
    body = re.sub(r"[ \t]{3,}", " ", body)

    return body, (hits if body != original else 0)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    with Session(engine) as session:
        docs = session.exec(text("select id, title, raw_text from mm_knowledge_document")).all()
        total_hits = 0
        affected = []
        for doc_id, title, body in docs:
            new, hits = scrub(body or "")
            if hits:
                affected.append((doc_id, str(title), hits))
                total_hits += hits

        print(f"受影响资料 {len(affected)} 份，清除 {total_hits} 处来源痕迹")
        print(f"{'资料':>6} {'处数':>5}  标题")
        print("-" * 70)
        for doc_id, title, hits in sorted(affected, key=lambda x: -x[2])[:25]:
            print(f"{doc_id:>6} {hits:>5}  {title[:34]}")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        for doc_id, _title, body in docs:
            new, hits = scrub(body or "")
            if hits:
                session.exec(
                    text("update mm_knowledge_document set raw_text=:r where id=:i").bindparams(
                        r=new, i=doc_id))
        session.commit()
        print(f"\n已写入 {len(affected)} 份资料")

        # 复验
        left = 0
        for doc_id, _title, body in session.exec(
                text("select id, title, raw_text from mm_knowledge_document")).all():
            _new, hits = scrub(body or "")
            left += hits
        print(f"复验：残留 {left} 处")

        courses = [r[0] for r in session.exec(
            text("select distinct course_uuid from mm_knowledge_document")).all()]
        for course in courses:
            print(f"重建索引 {course[:14]}：{indexing.index_course(session, course)}")
        print(f"当前 {session.exec(text('select count(*) from mm_knowledge_chunk')).one()[0]:,} 个分块")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
