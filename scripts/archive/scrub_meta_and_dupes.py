#!/usr/bin/env python3
"""清除知识库正文里的元信息/内部文件名/重复问答段。

三类噪声（逐块读 doc21-doc42 设备使用与维护时发现）
--------------------------------------------------
1. **资料说明元信息**：导入时生成的说明文字
   「本资料为「XX」的问答知识卡片集合，共 N 条，由工业设备说明书与机械设计手册的
   原始问答整理而成。」——不是知识，22 份资料每份都有。
2. **内部文件名/零件图号泄漏**：
   「机械设计手册(第七版)第4卷11.pdf」「GX-214RZN651B-10.pdf」
   「JY-924X3 N650A-50.pdf」「92115 N651A」「214RZN651B」
   ——PDF 文件名与内部零件图号混进正文，学生看到无意义。
3. **重复问答段**：同一份资料内，相邻分块重复同一组问答
   （doc27#2 与 #3 重复 DCT 三条、doc28#0 与 #1 重复振动等级三条）——
   分块边界重叠导致的重复，检索会出现两条一模一样的引用。

规则
----
- 元信息：整句删（正则锚定「本资料为」到「整理而成。」）。
- 文件名：只删 `.pdf` 文件名与图号模式，保留前后文。
- 重复段：只在**同一资料内**检测，若后块的前 N 字已在前块尾部出现，
  且重复长度 > 60 字，则从后块剥离重复部分。

用法：
    python scripts/scrub_meta_and_dupes.py            # 预览
    python scripts/scrub_meta_and_dupes.py --apply    # 写入并重建索引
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

# ① 资料说明元信息（整句删）
META = re.compile(
    r"本资料为[^\n]{0,80}?的问答知识卡片集合[，,]?\s*共\s*\d+\s*条[，,]?\s*"
    r"由[^\n]{0,60}?整理而成[。．]?")

# ② 内部文件名 / 零件图号
# 只匹配「空白/标点 + 文件名 + .pdf」，不吞题干。
# 旧版 [\w一-龥]{2,40}\.pdf 贪婪匹配，会把「PIPE (VDA) 下料工序…」一起吃掉，
# 导致 doc32 题干主语丢失、GX-214RZN651B- 前缀残留。
PDF_NAME = re.compile(r"(?<![\w一-龥])([A-Za-z0-9][\w\-一-龥]{0,30}\.pdf)")
# 设备课内部零件图号（doc32 实测：92115 N651A 出现在题干里，学生看到无意义）。
# 只删题干里的图号，**不删**答案中的图号（如「零件图号是多少 TBC14966R01」是真实知识点）。
# 也不碰英文资料的 ASTM/STP 标准号——那是正常学术引用。
PART_NO_IN_QUESTION = re.compile(
    r"(?<=[?？]\s)|(?<=^)\s*\d{5}\s?[A-Z]\d{3}[A-Z]?\s*(?=\d{3,6}\s)|"
    r"(?<=\s)\d{5}\s?[A-Z]\d{3}[A-Z]?(?=\s*(?:进厂检|工序|工序名|数控))")
# 分块本身有 OVERLAP_CHARS=80 的重叠，重复必须显著大于它才算真重复。
# 实测：相邻块重叠 80-100 字是正常的，>150 字才是内容重复。
MIN_DUP = 150


def find_overlap(prev: str, cur: str) -> int:
    """后块开头有多少字已在前块尾部出现过（最长重叠）。

    只统计**超过正常分块重叠**的部分：分块策略本身带 80 字重叠，
    所以 80-100 字的重叠是设计使然，不是内容重复。
    """
    max_n = min(len(prev), len(cur), 500)
    for n in range(max_n, MIN_DUP - 1, -1):
        if prev.endswith(cur[:n]):
            return n
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    with Session(engine) as session:
        docs = session.exec(
            text("select id, title, raw_text from mm_knowledge_document")).all()

        meta_hits = 0
        pdf_hits = 0
        dup_hits = 0
        affected_meta: list[tuple[int, str, int]] = []
        affected_pdf: list[tuple[int, str, int]] = []
        affected_dup: list[tuple[int, str, int]] = []

        for doc_id, title, body in docs:
            body = body or ""
            # ① 元信息
            ms = META.findall(body)
            if ms:
                meta_hits += len(ms)
                affected_meta.append((doc_id, str(title), len(ms)))
            # ② PDF 名
            ps = PDF_NAME.findall(body)
            if ps:
                pdf_hits += len(ps)
                affected_pdf.append((doc_id, str(title), len(ps)))

        # ③ 重复段（按分块查）
        rows = session.exec(
            text("select id, document_id, chunk_index, text from mm_knowledge_chunk "
                 "order by document_id, chunk_index")).all()
        by_doc: dict[int, list[tuple[int, int, str]]] = {}
        for chunk_id, doc_id, idx, body in rows:
            by_doc.setdefault(doc_id, []).append((chunk_id, idx, body or ""))

        dup_plan: list[tuple[int, int, str]] = []
        for doc_id, chunks in by_doc.items():
            for i in range(1, len(chunks)):
                prev = chunks[i - 1][2]
                cur_id, cur_idx, cur = chunks[i]
                n = find_overlap(prev, cur)
                if n:
                    dup_plan.append((cur_id, doc_id, cur[n:]))
                    dup_hits += 1
        for cur_id, doc_id, _new in dup_plan:
            title = session.exec(
                text("select title from mm_knowledge_document where id=:i").bindparams(
                    i=doc_id)).one_or_none()
            affected_dup.append((doc_id, str(title[0]) if title else "?", 1))

        print(f"① 资料说明元信息：{meta_hits} 处，涉及 {len(affected_meta)} 份资料")
        print(f"② PDF 文件名：{pdf_hits} 处，涉及 {len(affected_pdf)} 份资料")
        print(f"③ 重复段：{dup_hits} 处，涉及 {len(affected_dup)} 份资料")
        print()
        if affected_meta[:8]:
            print("元信息样例：")
            for doc_id, title, n in affected_meta[:8]:
                print(f"  doc{doc_id} 「{title[:24]}」{n} 处")
        if affected_pdf[:8]:
            print("PDF 名样例：")
            for doc_id, title, n in affected_pdf[:8]:
                print(f"  doc{doc_id} 「{title[:24]}」{n} 处")
        if affected_dup[:8]:
            print("重复段样例：")
            for doc_id, title, n in affected_dup[:8]:
                print(f"  doc{doc_id} 「{title[:24]}」{n} 处")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        # ---------- 执行 ----------
        for doc_id, _title, body in docs:
            body = body or ""
            new = META.sub("", body)
            new = PDF_NAME.sub("", new)
            new = PART_NO_IN_QUESTION.sub("", new)
            # 清理因此产生的多余空白
            new = re.sub(r"[ \t]{3,}", " ", new)
            if new != body:
                session.exec(
                    text("update mm_knowledge_document set raw_text=:r where id=:i").bindparams(
                        r=new, i=doc_id))
        session.commit()
        print(f"\n已清除元信息 {meta_hits} 处、PDF 名 {pdf_hits} 处")

        # 重复段：剥离（不用重建，避免 raw_text 重切后编号位移）
        for cur_id, _doc_id, new_body in dup_plan:
            if new_body.strip():
                session.exec(
                    text("update mm_knowledge_chunk set text=:t where id=:i").bindparams(
                        t=new_body, i=cur_id))
            else:
                session.exec(text("delete from mm_knowledge_chunk where id=:i").bindparams(i=cur_id))
        session.commit()
        print(f"已处理重复段 {dup_hits} 处")

        # 同步 chunk_count + 删空资料
        session.exec(text(
            "update mm_knowledge_document set chunk_count = "
            "(select count(*) from mm_knowledge_chunk k where k.document_id = "
            " mm_knowledge_document.id)"))
        session.commit()
        for doc_id, in session.exec(
                text("select id from mm_knowledge_document d where not exists "
                     "(select 1 from mm_knowledge_chunk k where k.document_id=d.id)")).all() or []:
            session.exec(text("delete from mm_knowledge_document where id=:i").bindparams(i=doc_id))
            print(f"doc{doc_id} 已空，整份删除")
        session.commit()

        # 重建索引（raw_text 变了）
        for course in [r[0] for r in session.exec(
                text("select distinct course_uuid from mm_knowledge_document")).all()]:
            print(f"重建索引 {indexing.index_course(session, course)}")

        # 复验
        rows = session.exec(text("select id, raw_text from mm_knowledge_document")).all()
        left_meta = sum(len(META.findall(b or "")) for _i, b in rows)
        left_pdf = sum(len(PDF_NAME.findall(b or "")) for _i, b in rows)
        print(f"\n复验：元信息残留 {left_meta} 处、PDF 名残留 {left_pdf} 处")
        total = session.exec(text("select count(*) from mm_knowledge_chunk")).one()[0]
        docs_n = session.exec(text("select count(*) from mm_knowledge_document")).one()[0]
        print(f"当前 {docs_n} 份资料 / {total:,} 个分块")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
