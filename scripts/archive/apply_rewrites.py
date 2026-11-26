#!/usr/bin/env python3
"""应用「逐块重写」决策（用户 2026-11-18 要求：不用扫描，逐块读写，把乱码改写成通顺知识点）。

决策文件格式（JSON Lines）
  {"op":"rewrite_raw", "doc":123, "new_raw":"整份修正后的 raw_text"}
      —— 小资料用（整份替换，最稳，不会被索引重建覆盖）
  {"op":"sub", "doc":123, "find":"乱码原文", "replace":"正确文本", "reason":"…"}
      —— 大资料用（精确定点替换，find 必须在该资料里唯一或计数已知）
  {"op":"rewrite_chunk", "doc":123, "idx":4, "new_text":"…"}
      —— 单块替换（仅用于 raw_text 无法定位的极少数情况，会被 reindex 覆盖，慎用）

用法：
    python scripts/apply_rewrites.py /tmp/opencode/review/rew_1.json [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.services import indexing  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("files", nargs="+")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    ops = []
    for f in args.files:
        for ln, line in enumerate(Path(f).read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                ops.append(json.loads(line))
            except json.JSONDecodeError as e:
                print(f"  ! {f}:{ln} JSON 失败：{e}")

    print(f"载入 {len(ops)} 个操作：{dict(Counter(o['op'] for o in ops))}")

    with Session(engine) as session:
        stats = Counter()
        for o in ops:
            op = o["op"]
            if op == "rewrite_raw":
                doc = o["doc"]
                row = session.exec(
                    text("select raw_text from mm_knowledge_document where id=:i").bindparams(
                        i=doc)).one_or_none()
                if not row:
                    print(f"  ! doc{doc} 不存在")
                    continue
                old_len = len(row[0] or "")
                new = o["new_raw"]
                session.exec(
                    text("update mm_knowledge_document set raw_text=:r where id=:i").bindparams(
                        r=new, i=doc))
                stats["rewrite_raw"] += 1
                print(f"  rewrite_raw doc{doc}: {old_len:,} → {len(new):,} 字符")

            elif op == "sub":
                doc, find, rep = o["doc"], o["find"], o["replace"]
                row = session.exec(
                    text("select raw_text from mm_knowledge_document where id=:i").bindparams(
                        i=doc)).one_or_none()
                if not row:
                    print(f"  ! doc{doc} 不存在")
                    continue
                body = row[0] or ""
                n = body.count(find)
                if n == 0:
                    print(f"  ! sub doc{doc}：find 未命中 {find[:40]!r}")
                    continue
                session.exec(
                    text("update mm_knowledge_document set raw_text=:r where id=:i").bindparams(
                        r=body.replace(find, rep), i=doc))
                stats["sub"] += n
                print(f"  sub doc{doc}: {find[:30]!r} → {rep[:30]!r}（{n} 处）")

            elif op == "rewrite_chunk":
                n = session.exec(
                    text("update mm_knowledge_chunk set text=:t where document_id=:d and chunk_index=:i").bindparams(
                        t=o["new_text"], d=o["doc"], i=o["idx"])).rowcount
                if n:
                    stats["rewrite_chunk"] += 1
                    print(f"  rewrite_chunk doc{o['doc']}#{o['idx']}")
                else:
                    print(f"  ! rewrite_chunk doc{o['doc']}#{o['idx']} 未命中")

        if args.dry_run:
            print("\n（dry-run，未写入）")
            return 0

        session.commit()
        session.exec(text(
            "update mm_knowledge_document set chunk_count = "
            "(select count(*) from mm_knowledge_chunk k where k.document_id = "
            " mm_knowledge_document.id)"))
        session.commit()
        for doc_id, in session.exec(
                text("select id from mm_knowledge_document d where not exists "
                     "(select 1 from mm_knowledge_chunk k where k.document_id=d.id)")).all() or []:
            session.exec(text("delete from mm_knowledge_document where id=:i").bindparams(i=doc_id))
            print(f"  doc{doc_id} 已空，整份删除")
        session.commit()
        for course in [r[0] for r in session.exec(
                text("select distinct course_uuid from mm_knowledge_document")).all()]:
            print(f"重建索引 {indexing.index_course(session, course)}")

        bad = session.exec(text(
            "select count(*) from (select d.id from mm_knowledge_document d "
            "left join mm_knowledge_chunk k on k.document_id=d.id "
            "group by d.id having count(k.id)<>d.chunk_count)")).one()[0]
        docs_n = session.exec(text("select count(*) from mm_knowledge_document")).one()[0]
        total = session.exec(text("select count(*) from mm_knowledge_chunk")).one()[0]
        print(f"\n已应用：{dict(stats)}")
        print(f"当前 {docs_n} 份资料 / {total:,} 个分块；chunk_count 不一致 {bad} 个")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
