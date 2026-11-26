#!/usr/bin/env python3
"""逐章输出知识点树 + 每章挂载的资料，供人工核对知识点是否正确。

按章打印：章名、节名、每节/每章挂的资料标题与分块数。
只读，不改数据。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402

COURSES = [
    ("course_11cfafe186254f9c9555", "机械原理（孙恒 14 章）"),
    ("course_547da46266ec4d0d94ea", "机械设计（濮良贵 18 章）"),
]


def main() -> int:
    with Session(engine) as session:
        for course_uuid, label in COURSES:
            print(f"\n{'=' * 100}")
            print(f"{label}")
            print(f"{'=' * 100}")
            rows = session.exec(
                text("select id, code, parent_code, title, chapter from mm_knowledge_point "
                     "where course_uuid=:c order by order_index, id").bindparams(c=course_uuid)
            ).all()
            chapters = [r for r in rows if r[2] in (None, "ROOT")]
            for kp_id, code, _parent, title, chapter in chapters:
                docs = session.exec(
                    text("select id, title, chunk_count from mm_knowledge_document "
                         "where kp_id=:k order by chunk_count desc").bindparams(k=kp_id)
                ).all()
                total_chunks = sum(d[2] for d in docs)
                print(f"\n【{code}】{title}  ({chapter})")
                print(f"    资料 {len(docs)} 份 / {total_chunks:,} 块")
                for doc_id, doc_title, cc in docs[:14]:
                    print(f"      · {str(doc_title)[:44]:46s} {cc:>4} 块")
                if len(docs) > 14:
                    print(f"      … 另 {len(docs) - 14} 份")
                sections = [r for r in rows if r[2] == code]
                if sections:
                    print(f"    节（{len(sections)}）:")
                    for sid, scode, _p, stitle, _ch in sections:
                        sdocs = session.exec(
                            text("select count(*) from mm_knowledge_document where kp_id=:k").bindparams(
                                k=sid)).one()[0]
                        schunks = session.exec(
                            text("select count(*) from mm_knowledge_chunk where kp_id=:k").bindparams(
                                k=sid)).one()[0]
                        flag = "" if sdocs else "  ← 无资料"
                        print(f"      {scode:10s} {str(stitle)[:34]:36s} {sdocs:>2} 份 / {schunks:>4} 块{flag}")
                else:
                    print("    节：无（只有章级）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
