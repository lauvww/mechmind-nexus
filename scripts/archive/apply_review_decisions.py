#!/usr/bin/env python3
"""应用子代理的逐块审查决策。

决策文件格式（JSON Lines，每行一个操作）：
  {"op": "replace", "find": "错字", "replace": "正确", "reason": "OCR 错字，上下文已验证"}
      —— 全库 raw_text 级文本替换（错字/图表述/书名残留）
  {"op": "delete_chunk", "doc": 123, "idx": 4, "reason": "整块是书籍营销广告，无知识点"}
      —— 删除单个分块
  {"op": "fix_chunk", "doc": 123, "idx": 4, "new_text": "...", "reason": "..."}
      —— 改写单个分块正文
  {"op": "delete_doc", "doc": 123, "reason": "整份纯噪声/重复副本"}
      —— 删除整份资料（连带其全部分块）

用法：
    python scripts/apply_review_decisions.py /tmp/opencode/review/batch_1.json [...]
    python scripts/apply_review_decisions.py --dry-run /tmp/opencode/review/*.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.services import indexing  # noqa: E402


def load(files: list[str]) -> list[dict]:
    ops: list[dict] = []
    for f in files:
        for ln, line in enumerate(Path(f).read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                ops.append(json.loads(line))
            except json.JSONDecodeError as e:
                print(f"  ! {f}:{ln} JSON 解析失败：{e}，跳过")
    return ops


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("files", nargs="+")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-reindex", action="store_true")
    args = parser.parse_args()

    ops = load(args.files)
    by_op: dict[str, list[dict]] = {}
    for o in ops:
        by_op.setdefault(o.get("op", "?"), []).append(o)

    print(f"载入 {len(ops)} 个操作：" +
          "，".join(f"{k} {len(v)}" for k, v in sorted(by_op.items())))

    with Session(engine) as session:
        # ---- replace：全库文本替换 ----
        for o in by_op.get("replace", []):
            find, rep = o.get("find", ""), o.get("replace", "")
            if not find:
                continue
            rows = session.exec(text("select id, raw_text from mm_knowledge_document")).all()
            hit = 0
            for doc_id, body in rows:
                if find in (body or ""):
                    session.exec(
                        text("update mm_knowledge_document set raw_text=:r where id=:i").bindparams(
                            r=(body or "").replace(find, rep), i=doc_id))
                    hit += 1
            print(f"  replace {find!r} → {rep!r}：{hit} 份资料")

        # ---- delete_chunk ----
        for o in by_op.get("delete_chunk", []):
            n = session.exec(
                text("delete from mm_knowledge_chunk where document_id=:d and chunk_index=:i").bindparams(
                    d=o["doc"], i=o["idx"])).rowcount
            if n:
                print(f"  delete_chunk doc{o['doc']}#{o['idx']}")

        # ---- fix_chunk ----
        for o in by_op.get("fix_chunk", []):
            n = session.exec(
                text("update mm_knowledge_chunk set text=:t where document_id=:d and chunk_index=:i").bindparams(
                    t=o["new_text"], d=o["doc"], i=o["idx"])).rowcount
            if n:
                print(f"  fix_chunk doc{o['doc']}#{o['idx']}")

        # ---- delete_doc ----
        for o in by_op.get("delete_doc", []):
            session.exec(text("delete from mm_knowledge_chunk where document_id=:d").bindparams(d=o["doc"]))
            session.exec(text("delete from mm_knowledge_document where id=:d").bindparams(d=o["doc"]))
            print(f"  delete_doc doc{o['doc']}（{o.get('reason','')[:40]}）")

        if args.dry_run:
            print("\n（dry-run，未写入）")
            return 0

        session.commit()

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
            print(f"  doc{doc_id} 已空，整份删除")
        session.commit()

        # 清 bm25_terms（raw_text 变了，索引失效）
        session.exec(text("update mm_knowledge_chunk set bm25_terms='[]'"))
        session.commit()

        if not args.no_reindex:
            for course in [r[0] for r in session.exec(
                    text("select distinct course_uuid from mm_knowledge_document")).all()]:
                print(f"重建索引 {indexing.index_course(session, course)}")

        bad = session.exec(text(
            "select count(*) from (select d.id from mm_knowledge_document d "
            "left join mm_knowledge_chunk k on k.document_id=d.id "
            "group by d.id having count(k.id)<>d.chunk_count)")).one()[0]
        docs_n = session.exec(text("select count(*) from mm_knowledge_document")).one()[0]
        total = session.exec(text("select count(*) from mm_knowledge_chunk")).one()[0]
        print(f"\n当前 {docs_n} 份资料 / {total:,} 个分块；chunk_count 不一致 {bad} 个")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
