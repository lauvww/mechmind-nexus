#!/usr/bin/env python3
"""按 doc 区间打印分块正文，供逐块阅读。

用法：
    python scripts/dump_chunks.py 3            # 单份
    python scripts/dump_chunks.py 177 185      # 区间
    python scripts/dump_chunks.py 395 --len 120 # 截断
"""
import argparse, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
from sqlalchemy import text
from sqlmodel import Session
from app.db import engine

ap = argparse.ArgumentParser()
ap.add_argument("doc_id", type=int)
ap.add_argument("doc_id2", type=int, nargs="?", default=None)
ap.add_argument("--len", type=int, default=100000, dest="maxlen")
a = ap.parse_args()
lo, hi = a.doc_id, a.doc_id2 or a.doc_id
with Session(engine) as session:
    docs = session.exec(text(
        "select id, title from mm_knowledge_document where id between :x and :y order by id"
    ).bindparams(x=lo, y=hi)).all()
    for doc_id, title in docs:
        rows = session.exec(text(
            "select chunk_index, text from mm_knowledge_chunk where document_id=:d order by chunk_index"
        ).bindparams(d=doc_id)).all()
        body = session.exec(text(
            "select raw_text from mm_knowledge_document where id=:d").bindparams(d=doc_id)).one()[0] or ""
        print(f"##### doc{doc_id} 「{title}」{len(rows)} 块 / {len(body):,} 字符 #####")
        for idx, t in rows:
            t = t or ""
            if len(t) > a.maxlen:
                t = t[:a.maxlen] + f" …[截断，全长 {len(t)}]"
            print(f"--- #{idx} ({len(t)}字) ---")
            print(t)
        print()
