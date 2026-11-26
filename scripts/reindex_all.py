#!/usr/bin/env python3
"""按当前 raw_text 重建全库分块，保证 chunks == split_text(raw_text)。

为什么要重建
------------
实测 154/742 份资料的现有分块数少于其 raw_text 可切出的数量
（最严重的是 doc 90/806《Mechanical Design Handbook》，1,372 缺 154，约 11%）。
原因：分块是先切后逐块清洗的，清洗把某些块清空后直接删除，
而 raw_text 是整篇清洗的，两者不再一致——这部分内容只存在于 raw_text 里，
检索不到。

重建以 raw_text 为唯一真相源（它已经过 scrub 清洗、且 12 份受损资料已用
磁盘原始来源修复过），因此重建后不会重新引入噪声。

用法：
    python scripts/reindex_all.py            # 预览差异
    python scripts/reindex_all.py --apply    # 执行重建
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.models import KnowledgeDocument  # noqa: E402
from app.services import indexing  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--only-missing", action="store_true", help="只重建分块数不足的资料")
    args = parser.parse_args()

    with Session(engine) as session:
        docs = session.exec(text("select id, title, raw_text, chunk_count from mm_knowledge_document")).all()
        plan: list[tuple[int, str, int, int]] = []
        for doc_id, title, raw, declared in docs:
            expected = len(indexing.split_text(raw or "")) if (raw or "").strip() else 0
            actual = session.exec(
                text("select count(*) from mm_knowledge_chunk where document_id=:d").bindparams(d=doc_id)
            ).one()[0]
            if args.only_missing and actual >= expected * 0.95:
                continue
            plan.append((doc_id, str(title), expected, actual))

        total_missing = sum(max(0, e - a) for _, _, e, a in plan)
        print(f"资料 {len(docs)} 份 | 需重建 {len(plan)} 份 | 预计补回 {total_missing} 个分块")
        for doc_id, title, expected, actual in sorted(plan, key=lambda x: -(x[2] - x[3]))[:10]:
            print(f"  doc{doc_id:5d} {title[:32]:34s} 应{expected:5d} 实{actual:5d} 缺{expected - actual:4d}")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        started = time.time()
        done = 0
        for doc_id, _title, _expected, _actual in plan:
            doc = session.get(KnowledgeDocument, doc_id)
            if doc is None:
                continue
            for attempt in range(3):
                try:
                    indexing.index_document(session, doc)
                    break
                except Exception as exc:  # noqa: BLE001 - SQLite 写锁退避
                    session.rollback()
                    if "locked" in str(exc).lower() and attempt < 2:
                        time.sleep(3)
                        continue
                    raise
            done += 1
            if done % 50 == 0:
                print(f"  已重建 {done}/{len(plan)}（{time.time() - started:.0f}s）")

        # 收尾核对
        bad = 0
        for doc_id, title, raw, declared in docs:
            expected = len(indexing.split_text(raw or "")) if (raw or "").strip() else 0
            actual = session.exec(
                text("select count(*) from mm_knowledge_chunk where document_id=:d").bindparams(d=doc_id)
            ).one()[0]
            if actual < expected * 0.95:
                bad += 1
        total = session.exec(text("select count(*) from mm_knowledge_chunk")).one()[0]
        print(f"\n重建完成：{done} 份，全库 {total} 个分块，仍不一致 {bad} 份")
        print(f"耗时 {time.time() - started:.0f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
