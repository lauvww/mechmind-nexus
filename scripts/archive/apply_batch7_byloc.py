#!/usr/bin/env python3
"""按「定位特征」内容匹配来应用 batch_7 的决策（避免索引漂移误删）。

背景
----
子代理审查 doc807 期间，父会话并发应用了其他批次决策（删分块导致 chunk_index 漂移）。
子代理已在每条 reason 里附「定位特征：<内容片段>」。本脚本不信 idx，按内容重新定位。

规则
----
- 从 reason 解析「定位特征：X」
- 在指定 doc 的全部分块里搜 X：
  - 恰好 1 个匹配 → 用它的**真实 chunk_index** 执行
  - 0 个匹配     → 跳过并报告（可能已被其他批次删掉）
  - >1 个匹配    → 跳过并报告（特征不唯一，需人工）
- 无定位特征的操作 → 回退用 idx，但要求 idx 处文本前 60 字与 reason 前 60 字有重叠

用法：
    python scripts/apply_batch7_byloc.py            # 预览
    python scripts/apply_batch7_byloc.py --apply    # 执行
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

DECISION = Path("/tmp/opencode/review/batch_7.json")
LOC = re.compile(r"定位特征[:：]\s*(.+?)\s*$")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--no-reindex", action="store_true")
    args = parser.parse_args()

    ops = [json.loads(l) for l in DECISION.read_text(encoding="utf-8").splitlines()
           if l.strip() and not l.startswith("#")]

    with Session(engine) as session:
        # 只处理 doc807/doc808 的 delete/fix（replace 由父会话已处理或单独应用）
        chunk_ops = [o for o in ops
                     if o.get("op") in ("delete_chunk", "fix_chunk")]
        print(f"载入 {len(chunk_ops)} 个 delete/fix 操作")

        # 预加载 doc807/doc808 的全部分块
        cache: dict[int, dict[int, str]] = {}
        for doc in sorted({o["doc"] for o in chunk_ops}):
            rows = session.exec(
                text("select chunk_index, text from mm_knowledge_chunk where document_id=:d").bindparams(
                    d=doc)).all()
            cache[doc] = {idx: (t or "") for idx, t in rows}
            print(f"  doc{doc}: {len(cache[doc])} 块")

        resolved: list[tuple[dict, int, str]] = []
        skipped: list[tuple[dict, str]] = []
        for o in chunk_ops:
            doc = o["doc"]
            reason = o.get("reason", "")
            m = LOC.search(reason)
            if not m:
                skipped.append((o, "无定位特征"))
                continue
            probe = m.group(1)
            hits = [idx for idx, t in cache[doc].items() if probe in t]
            if len(hits) == 1:
                resolved.append((o, hits[0], probe))
            elif not hits:
                skipped.append((o, f"定位特征 0 匹配：{probe[:40]!r}"))
            else:
                skipped.append((o, f"定位特征 {len(hits)} 匹配（不唯一）：{probe[:40]!r}"))

        print(f"\n可定位 {len(resolved)} 个，跳过 {len(skipped)} 个")
        for o, why in skipped[:15]:
            print(f"  跳过 doc{o['doc']}#{o.get('idx')}：{why}")

        # 抽验 5 个
        print("\n抽验 5 个定位结果：")
        for o, real_idx, probe in resolved[:5]:
            t = cache[o["doc"]][real_idx]
            print(f"  声明 doc{o['doc']}#{o['idx']} → 实际 #{real_idx}"
                  f"（声明特征 {probe[:30]!r}）")
            print(f"    实际文本开头：{t[:70]!r}")

        if not args.apply:
            print("\n（预览模式，未写入。加 --apply 执行）")
            return 0

        # 执行
        done = 0
        for o, real_idx, _probe in resolved:
            if o["op"] == "delete_chunk":
                session.exec(
                    text("delete from mm_knowledge_chunk where document_id=:d and chunk_index=:i").bindparams(
                        d=o["doc"], i=real_idx))
            else:
                session.exec(
                    text("update mm_knowledge_chunk set text=:t where document_id=:d and chunk_index=:i").bindparams(
                        t=o["new_text"], d=o["doc"], i=real_idx))
            done += 1
        session.commit()
        print(f"\n已执行 {done} 个操作")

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
