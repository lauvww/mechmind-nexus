#!/usr/bin/env python3
"""精确清除分块里的丛书广告片段（保留同块内的目录/正文）。

上一轮（apply_chunk_review.py）整块删了 doc2387#4/#5、doc2527#1/#5/#6、doc2430#0-#6。
本轮处理**残留的两个块**：doc2527#7 和 doc2387#6——它们前半是丛书书目清单
（有机化学/数学分析/分析化学/传热学/化工原理/工程热力学/物理化学/量子力学/
生物化学/流体力学/材料力学/普通物理），后半才是目录。

这两个块不能整块删（后半的目录有检索价值），只删广告片段。

为什么不能整块删：目录本身也是噪声，但删了会让分块数变化、chunk_index 位移，
影响 apply_chunk_review.py 里其他按 index 定位的决策。所以只做片段级清除。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.services import indexing  # noqa: E402

# 丛书广告：一串「XX 名校考研真题详解」「XX 知识精要与真题详解」
SERIES_RUN = re.compile(
    r"(?:[\u4e00-\u9fa5]{2,8}\s*(?:名校考研真题详解|知识精要与真题详解)\s*[。．.\s]*){3,}")

# 目标：整个文档都是丛书广告/前言/目录的，按 document_id + chunk_index 删
# （不用 chunk_id——index_course 重建后 chunk_id 会变）
DELETE_WHOLE = [
    # (document_id, chunk_index, 说明)
    (2387, 4, "doc2387#4 编写说明 + 丛书书目清单"),
    (2387, 5, "doc2387#5 整块丛书书目清单（细胞生物学/信号与系统/分子生物学…）"),
    (2387, 6, "doc2387#6 书目清单尾部 + 目录开头"),
    (2527, 5, "doc2527#5 丛书书目清单 + 编者声明"),
    (2527, 6, "doc2527#6 整块丛书书目清单（有机化学/数学分析/分析化学/传热学…）"),
    (2527, 7, "doc2527#7 书目清单尾部 + 目录开头"),
]


def main() -> int:
    """从 raw_text 源头清除丛书广告区，再重建分块。

    为什么改 raw_text 而不是删分块：`index_course()` 按 raw_text 重新切分，
    删掉的分块会被重建还原（实测：删 6 块 → 复查仍 6 处）。必须从源头改。
    """
    with Session(engine) as session:
        # 广告区边界：从丛书名（理工科考研辅导系列 / 电路名校考研真题详解）
        # 到书目清单结束（普通物理知识精要与真题详解。）
        START_MARKERS = ["理工科考研辅导系列", "电路名校考研真题详解"]
        END_MARKER = "普通物理知识精要与真题详解"

        changed = 0
        for doc_id in (2387, 2527):
            row = session.exec(
                text("select raw_text from mm_knowledge_document where id=:i").bindparams(
                    i=doc_id)).one_or_none()
            if not row:
                continue
            body = row[0] or ""
            start = next((body.find(m) for m in START_MARKERS if body.find(m) >= 0), -1)
            end_pos = body.find(END_MARKER)
            end = body.find("。", end_pos) + 1 if end_pos >= 0 else -1
            if start < 0 or end <= start:
                print(f"doc{doc_id} 广告区定位失败（start={start}, end={end}），跳过")
                continue
            # 同时清掉广告区之前的「编写说明」段（错漏不可避免…不甚感激）
            prefix = body[:start]
            m = re.search(r"编写而成[\s\S]{0,400}?(?:不甚感激|请与编辑或编者联系|不能一一核实其最终出处)[。．.]?",
                          prefix)
            if m:
                start = m.start()
            new = (body[:start] + body[end:])
            new = re.sub(r"[ \t]{3,}", " ", new)
            session.exec(
                text("update mm_knowledge_document set raw_text=:r where id=:i").bindparams(
                    r=new, i=doc_id))
            session.commit()
            changed += 1
            print(f"doc{doc_id}：{len(body):,} → {len(new):,} 字"
                  f"（清除 {len(body) - len(new):,} 字广告/编写说明）")
            print(f"  剩余开头：{new[:70]}")

        # 重建索引（分块按新 raw_text 重新切）
        for doc_id in (2387, 2527):
            row = session.exec(
                text("select course_uuid from mm_knowledge_document where id=:i").bindparams(
                    i=doc_id)).one_or_none()
            if row:
                print(f"重建索引 {indexing.index_course(session, row[0])}")

        # 全库复查：raw_text 与分块两级
        rows = session.exec(text("select id, raw_text from mm_knowledge_document")).all()
        left_docs = []
        for doc_id, body in rows:
            m = SERIES_RUN.search(body or "")
            if m and len(m.group(0)) >= 40:
                left_docs.append((doc_id, m.group(0)[:50]))
        print(f"\n全库复查（raw_text 级）：丛书广告残留 {len(left_docs)} 份")
        for doc_id, sample in left_docs[:5]:
            print(f"  doc{doc_id} …{sample}…")

        rows = session.exec(text("select id, text from mm_knowledge_chunk")).all()
        left_chunks = [c for c, b in rows
                       if (m := SERIES_RUN.search(b or "")) and len(m.group(0)) >= 40]
        print(f"全库复查（分块级）：丛书广告残留 {len(left_chunks)} 块")

        total = session.exec(text("select count(*) from mm_knowledge_chunk")).one()[0]
        docs = session.exec(text("select count(*) from mm_knowledge_document")).one()[0]
        print(f"\n当前 {docs} 份资料 / {total:,} 个分块")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
