#!/usr/bin/env python3
"""清理没有任何知识点关联的"孤儿知识内容"。

删除课程/知识点只解除内容关联（正文可能被别的课程复用），因此库里可能留下
没有任何 ``mm_chunk_knowledge_point`` 行的内容。这些内容检索不到、也无人引用，
白白占用向量空间，由本脚本按需回收。

用法
----
    docker compose run --rm api python scripts/ops/database/prune_orphan_chunks.py          # 只看数量
    docker compose run --rm api python scripts/ops/database/prune_orphan_chunks.py --apply  # 真正删除

默认读写 ``MECHMIND_DB_PATH``；可用 ``--db`` 指向副本。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

PROJ = Path(__file__).resolve().parents[3]
SERVER = PROJ / "server"
sys.path.insert(0, str(SERVER))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="清理孤儿知识内容")
    parser.add_argument("--apply", action="store_true", help="真正删除（默认只统计）")
    parser.add_argument("--db", default=None, help="覆盖 MECHMIND_DB_PATH")
    args = parser.parse_args(argv)

    if args.db:
        os.environ["MECHMIND_DB_PATH"] = args.db

    from sqlalchemy import delete, func, select
    from sqlmodel import Session

    from app.config import settings
    from app.db import engine
    from app.models import ChunkKnowledgePoint, KnowledgeChunk
    from app.services.knowledge.cache import invalidate_retrieval

    with Session(engine) as session:
        linked = select(ChunkKnowledgePoint.chunk_id)
        orphan_ids = [
            int(row)
            for row in session.exec(
                select(KnowledgeChunk.id).where(KnowledgeChunk.id.not_in(linked))  # type: ignore[attr-defined]
            ).all()
        ]
        total = len(session.exec(select(KnowledgeChunk.id)).all())
        print(f"数据库：{settings.db_file}")
        print(f"知识内容 {total} 条，其中孤儿 {len(orphan_ids)} 条")
        if not orphan_ids:
            return 0
        if not args.apply:
            print("这是预览（未删除）。加 --apply 执行。")
            return 0
        for start in range(0, len(orphan_ids), 500):
            session.exec(
                delete(KnowledgeChunk).where(
                    KnowledgeChunk.id.in_(orphan_ids[start : start + 500])  # type: ignore[attr-defined]
                )
            )
        session.commit()
        # 删除了正文与随外键级联的向量行：清全库向量矩阵与 FTS 统计。
        invalidate_retrieval(vectors_changed=True)
        print(f"已删除 {len(orphan_ids)} 条孤儿内容（向量随外键级联）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
